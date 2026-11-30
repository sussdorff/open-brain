"""Host-local, read-only SQLite FTS5 index over allowlisted disk roots.

The index never leaves the host and never calls an embedding service: it uses
two FTS5 tables (``unicode61 remove_diacritics 2`` for word matches in German
and English, ``trigram`` for German compound parts) over verbatim chunks.
Files under the roots are only opened for reading.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from open_brain.personal_plane.config import ConfigError, DiskIndexConfig, hard_deny_reason
from open_brain.personal_plane.coverage import CoverageLedger

TEXT_SUFFIXES = frozenset(
    {
        ".md", ".markdown", ".txt", ".text", ".org", ".rst", ".tex", ".csv", ".tsv",
        ".json", ".yaml", ".yml", ".toml", ".html", ".htm", ".xml", ".eml", ".vcf", ".ics",
    }
)
ENCRYPTED_OR_CREDENTIAL_SUFFIXES = frozenset(
    {
        ".dmg", ".sparsebundle", ".sparseimage", ".kdbx", ".kdb", ".gpg", ".pgp", ".age",
        ".p12", ".pfx", ".pem", ".key", ".keychain", ".keychain-db", ".agilekeychain", ".opvault",
    }
)
VCS_DIR_NAMES = frozenset({".git", ".hg", ".svn"})
CHUNK_MAX_CHARS = 1500
_BINARY_PROBE_BYTES = 8192
_RRF_K = 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS roots (
    root_id TEXT PRIMARY KEY,
    root_path TEXT NOT NULL,
    host TEXT NOT NULL,
    snapshot_at TEXT,
    source_offline INTEGER NOT NULL DEFAULT 0,
    discovered INTEGER NOT NULL DEFAULT 0,
    indexed INTEGER NOT NULL DEFAULT 0,
    excluded INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS entries (
    root_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('indexed', 'excluded_by_rule', 'failed_with_reason')),
    reason TEXT,
    PRIMARY KEY (root_id, rel_path)
);
CREATE TABLE IF NOT EXISTS documents (
    doc_id INTEGER PRIMARY KEY,
    root_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    source_id TEXT NOT NULL UNIQUE,
    revision TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    encoding TEXT NOT NULL,
    content TEXT NOT NULL,
    indexed_at TEXT NOT NULL,
    UNIQUE (root_id, rel_path)
);
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id INTEGER PRIMARY KEY,
    doc_id INTEGER NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    start_char INTEGER NOT NULL,
    end_char INTEGER NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, content='chunks', content_rowid='chunk_id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.chunk_id, new.text);
    INSERT INTO chunks_tri(rowid, text) VALUES (new.chunk_id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.chunk_id, old.text);
    INSERT INTO chunks_tri(chunks_tri, rowid, text) VALUES ('delete', old.chunk_id, old.text);
END;
"""
_TRIGRAM_TOKENIZERS = ("trigram remove_diacritics 1", "trigram")


def verify_span(content: str, start: int, end: int, text: str) -> bool:
    """True when ``text`` is exactly ``content[start:end]``."""
    return 0 <= start <= end <= len(content) and content[start:end] == text


def disk_source_id(host: str, root_id: str, rel_path: str) -> str:
    return f"disk:{host}:{root_id}:{rel_path}"


@dataclass(frozen=True)
class DiskHit:
    source_id: str
    root_id: str
    rel_path: str
    revision: str
    location: str
    start_char: int
    end_char: int
    start_line: int
    end_line: int
    text: str
    snapshot_at: str | None
    source_offline: bool


@dataclass(frozen=True)
class DiskDocument:
    source_id: str
    revision: str
    content: str


@dataclass(frozen=True)
class _Chunk:
    start: int
    end: int
    start_line: int
    end_line: int


def chunk_text(content: str, max_chars: int = CHUNK_MAX_CHARS) -> list[_Chunk]:
    """Split content into verbatim chunks of at most ``max_chars`` characters."""
    pieces: list[tuple[int, int]] = []
    for match in re.finditer(r"[^\n]*\S[^\n]*(?:\n[^\n]*\S[^\n]*)*", content):
        start, end = match.span()
        while end - start > max_chars:
            cut = content.rfind("\n", start, start + max_chars)
            if cut <= start:
                cut = start + max_chars
            pieces.append((start, cut))
            start = cut + 1 if content[cut : cut + 1] == "\n" else cut
        if end > start:
            pieces.append((start, end))
    merged: list[tuple[int, int]] = []
    for start, end in pieces:
        if merged and end - merged[-1][0] <= max_chars:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return [
        _Chunk(
            start=start,
            end=end,
            start_line=content.count("\n", 0, start) + 1,
            end_line=content.count("\n", 0, end) + 1,
        )
        for start, end in merged
    ]


def _decode(data: bytes) -> tuple[str, str] | None:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return None


def _fts_query(query: str, min_len: int) -> str | None:
    tokens = [t for t in re.findall(r"\w+", query.lower()) if len(t) >= min_len]
    if not tokens:
        return None
    return " OR ".join(f'"{token}"' for token in dict.fromkeys(tokens))


@dataclass
class _Outcome:
    outcome: str
    reason: str | None = None


class DiskIndex:
    """Read-only indexer and searcher for the configured roots."""

    def __init__(
        self,
        config: DiskIndexConfig,
        *,
        revoked: Callable[[str], bool] | None = None,
    ) -> None:
        config.validate()
        self._config = config
        self._revoked = revoked or (lambda _source_id: False)
        self._personal = {p.expanduser().resolve() for p in config.personal_repo_paths}
        self._opt_in = {p.expanduser().resolve() for p in config.opt_in_personal}
        for root in config.roots:
            resolved = root.path.expanduser().resolve()
            for repo in self._personal - self._opt_in:
                if resolved == repo or repo in resolved.parents:
                    raise ConfigError(f"root {root.root_id!r} lies in personal repo {repo} without opt-in")
        self._suffixes = TEXT_SUFFIXES | frozenset(config.extra_text_suffixes)
        self._path = config.index_path.expanduser()

    @property
    def policy_fingerprint(self) -> str:
        """Identity of what this index may release; changes when roots, host or opt-ins change."""
        identity = {
            "host": self._config.host,
            "roots": sorted([r.root_id, str(r.path.expanduser().resolve())] for r in self._config.roots),
            "hidden_personal_repos": sorted(str(p) for p in self._personal - self._opt_in),
        }
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    @property
    def config(self) -> DiskIndexConfig:
        return self._config

    @contextmanager
    def _connect(self, *, create: bool = True) -> Iterator[sqlite3.Connection]:
        if create:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        elif not self._path.exists():
            raise FileNotFoundError(str(self._path))
        conn = sqlite3.connect(self._path)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            if create:
                self._ensure_schema(conn)
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _ensure_schema(conn: sqlite3.Connection) -> None:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'chunks_tri'").fetchone()
        if not exists:
            last_error: sqlite3.OperationalError | None = None
            for tokenizer in _TRIGRAM_TOKENIZERS:
                try:
                    conn.execute(
                        "CREATE VIRTUAL TABLE chunks_tri USING fts5("
                        f"text, content='chunks', content_rowid='chunk_id', tokenize='{tokenizer}')"
                    )
                    break
                except sqlite3.OperationalError as exc:
                    last_error = exc
            else:  # pragma: no cover - SQLite without trigram support
                raise RuntimeError(f"SQLite FTS5 trigram tokenizer unavailable: {last_error}")
        conn.executescript(_SCHEMA)

    # -- indexing ---------------------------------------------------------

    def refresh(self) -> dict[str, CoverageLedger]:
        """Re-scan every root and return its coverage ledger."""
        now = datetime.now(UTC)
        with self._connect() as conn:
            configured = [root.root_id for root in self._config.roots]
            self._drop_unconfigured(conn, configured)
            for root in self._config.roots:
                path = root.path.expanduser()
                if not path.is_dir():
                    conn.execute(
                        "INSERT INTO roots(root_id, root_path, host, source_offline) VALUES (?, ?, ?, 1) "
                        "ON CONFLICT(root_id) DO UPDATE SET source_offline = 1",
                        (root.root_id, str(path), self._config.host),
                    )
                    continue
                outcomes = self._walk(root.root_id, path.resolve())
                self._store(conn, root.root_id, path.resolve(), outcomes, now)
        return self.ledgers(now=now)

    def _drop_unconfigured(self, conn: sqlite3.Connection, configured: list[str]) -> None:
        marks = ",".join("?" for _ in configured) or "''"
        conn.execute(f"DELETE FROM chunks WHERE doc_id IN (SELECT doc_id FROM documents WHERE root_id NOT IN ({marks}))", configured)
        conn.execute(f"DELETE FROM documents WHERE root_id NOT IN ({marks})", configured)
        conn.execute(f"DELETE FROM entries WHERE root_id NOT IN ({marks})", configured)
        conn.execute(f"DELETE FROM roots WHERE root_id NOT IN ({marks})", configured)

    def _source_id(self, root_id: str, rel: str) -> str:
        return disk_source_id(self._config.host, root_id, rel)

    def _walk(self, root_id: str, root: Path) -> dict[str, tuple[_Outcome, os.stat_result | None]]:
        results: dict[str, tuple[_Outcome, os.stat_result | None]] = {}
        stack: list[Path] = [root]
        while stack:
            directory = stack.pop()
            try:
                with os.scandir(directory) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except PermissionError:
                results[directory.relative_to(root).as_posix()] = (_Outcome("failed_with_reason", "permission_denied"), None)
                continue
            except OSError as exc:
                reason = f"os_error:{exc.__class__.__name__}"
                results[directory.relative_to(root).as_posix()] = (_Outcome("failed_with_reason", reason), None)
                continue
            for entry in entries:
                abs_path = Path(entry.path)
                rel = abs_path.relative_to(root).as_posix()
                outcome = self._classify(root_id, abs_path, rel, entry, stack)
                if outcome is not None:
                    results[rel] = outcome
        return results

    def _classify(
        self,
        root_id: str,
        abs_path: Path,
        rel: str,
        entry: os.DirEntry[str],
        stack: list[Path],
    ) -> tuple[_Outcome, os.stat_result | None] | None:
        try:
            if entry.is_symlink():
                return _Outcome("excluded_by_rule", "symlink"), None
            is_dir = entry.is_dir(follow_symlinks=False)
            is_file = entry.is_file(follow_symlinks=False)
        except OSError as exc:
            return _Outcome("failed_with_reason", f"os_error:{exc.__class__.__name__}"), None
        deny = hard_deny_reason(abs_path.parts, is_dir=is_dir)
        if deny:
            return _Outcome("excluded_by_rule", deny), None
        if is_dir:
            if entry.name in VCS_DIR_NAMES:
                return _Outcome("excluded_by_rule", "vcs_metadata"), None
            if abs_path in self._personal and abs_path not in self._opt_in:
                return _Outcome("excluded_by_rule", "personal_repo"), None
            if self._revoked(self._source_id(root_id, rel) + "/"):
                return _Outcome("excluded_by_rule", "revoked"), None
            stack.append(abs_path)
            return None
        if not is_file:
            return _Outcome("excluded_by_rule", "special_file"), None
        if self._revoked(self._source_id(root_id, rel)):
            return _Outcome("excluded_by_rule", "revoked"), None
        name = entry.name.lower()
        suffix = Path(name).suffix
        if suffix in ENCRYPTED_OR_CREDENTIAL_SUFFIXES:
            return _Outcome("excluded_by_rule", "encrypted_or_credential_container"), None
        if suffix not in self._suffixes:
            return _Outcome("excluded_by_rule", "unsupported_type"), None
        try:
            st = entry.stat(follow_symlinks=False)
        except PermissionError:
            return _Outcome("failed_with_reason", "permission_denied"), None
        except OSError as exc:
            return _Outcome("failed_with_reason", f"os_error:{exc.__class__.__name__}"), None
        if not stat.S_ISREG(st.st_mode):
            return _Outcome("excluded_by_rule", "special_file"), None
        if st.st_size > self._config.max_file_bytes:
            return _Outcome("excluded_by_rule", "too_large"), None
        return _Outcome("indexed"), st

    def _read(self, abs_path: Path) -> tuple[_Outcome, bytes | None]:
        try:
            with open(abs_path, "rb") as handle:
                data = handle.read(self._config.max_file_bytes + 1)
        except PermissionError:
            return _Outcome("failed_with_reason", "permission_denied"), None
        except OSError as exc:
            return _Outcome("failed_with_reason", f"os_error:{exc.__class__.__name__}"), None
        if len(data) > self._config.max_file_bytes:
            return _Outcome("excluded_by_rule", "too_large"), None
        if b"\x00" in data[:_BINARY_PROBE_BYTES]:
            return _Outcome("excluded_by_rule", "binary_content"), None
        return _Outcome("indexed"), data

    def _store(
        self,
        conn: sqlite3.Connection,
        root_id: str,
        root: Path,
        walked: dict[str, tuple[_Outcome, os.stat_result | None]],
        now: datetime,
    ) -> None:
        bound = conn.execute("SELECT root_path, host FROM roots WHERE root_id = ?", (root_id,)).fetchone()
        if bound is not None and tuple(bound) != (str(root), self._config.host):
            # The root id now names another directory or host: drop the old snapshot, reuse nothing.
            conn.execute(
                "DELETE FROM chunks WHERE doc_id IN (SELECT doc_id FROM documents WHERE root_id = ?)", (root_id,)
            )
            conn.execute("DELETE FROM documents WHERE root_id = ?", (root_id,))
        existing = {
            row[0]: (row[1], row[2], row[3])
            for row in conn.execute(
                "SELECT rel_path, size, mtime_ns, doc_id FROM documents WHERE root_id = ?", (root_id,)
            )
        }
        final: dict[str, _Outcome] = {}
        indexed_paths: set[str] = set()
        for rel, (outcome, st) in walked.items():
            if outcome.outcome != "indexed" or st is None:
                final[rel] = outcome
                continue
            known = existing.get(rel)
            if known and known[0] == st.st_size and known[1] == st.st_mtime_ns:
                final[rel] = outcome
                indexed_paths.add(rel)
                continue
            read_outcome, data = self._read(root / rel)
            if data is None:
                final[rel] = read_outcome
                continue
            decoded = _decode(data)
            if decoded is None:
                final[rel] = _Outcome("failed_with_reason", "undecodable")
                continue
            content, encoding = decoded
            self._replace_document(conn, root_id, rel, data, content, encoding, st, now)
            final[rel] = read_outcome
            indexed_paths.add(rel)

        stale = [rel for rel in existing if rel not in indexed_paths]
        for rel in stale:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (existing[rel][2],))
            conn.execute("DELETE FROM documents WHERE doc_id = ?", (existing[rel][2],))
        conn.execute("DELETE FROM entries WHERE root_id = ?", (root_id,))
        conn.executemany(
            "INSERT INTO entries(root_id, rel_path, outcome, reason) VALUES (?, ?, ?, ?)",
            [(root_id, rel, o.outcome, o.reason) for rel, o in final.items()],
        )
        counts = Counter(o.outcome for o in final.values())
        conn.execute(
            "INSERT INTO roots(root_id, root_path, host, snapshot_at, source_offline, discovered, indexed, excluded, failed) "
            "VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?) ON CONFLICT(root_id) DO UPDATE SET "
            "root_path = excluded.root_path, host = excluded.host, snapshot_at = excluded.snapshot_at, "
            "source_offline = 0, discovered = excluded.discovered, indexed = excluded.indexed, "
            "excluded = excluded.excluded, failed = excluded.failed",
            (
                root_id,
                str(root),
                self._config.host,
                now.isoformat(),
                len(walked),
                counts["indexed"],
                counts["excluded_by_rule"],
                counts["failed_with_reason"],
            ),
        )

    def _replace_document(
        self,
        conn: sqlite3.Connection,
        root_id: str,
        rel: str,
        data: bytes,
        content: str,
        encoding: str,
        st: os.stat_result,
        now: datetime,
    ) -> None:
        row = conn.execute(
            "SELECT doc_id FROM documents WHERE root_id = ? AND rel_path = ?", (root_id, rel)
        ).fetchone()
        if row:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (row[0],))
            conn.execute("DELETE FROM documents WHERE doc_id = ?", (row[0],))
        cursor = conn.execute(
            "INSERT INTO documents(root_id, rel_path, source_id, revision, size, mtime_ns, encoding, content, indexed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                root_id,
                rel,
                self._source_id(root_id, rel),
                hashlib.sha256(data).hexdigest(),
                st.st_size,
                st.st_mtime_ns,
                encoding,
                content,
                now.isoformat(),
            ),
        )
        doc_id = cursor.lastrowid
        conn.executemany(
            "INSERT INTO chunks(doc_id, start_char, end_char, start_line, end_line, text) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (doc_id, c.start, c.end, c.start_line, c.end_line, content[c.start : c.end])
                for c in chunk_text(content)
            ],
        )

    @staticmethod
    def _doc_ids(conn: sqlite3.Connection, entry: str) -> list[int]:
        """Documents a revocation entry covers (exact id, or everything under an entry ending in '/')."""
        if entry.endswith("/"):
            rows = conn.execute(
                "SELECT doc_id FROM documents WHERE source_id LIKE ? ESCAPE '\\'", (_like_prefix(entry),)
            )
        else:
            rows = conn.execute("SELECT doc_id FROM documents WHERE source_id = ?", (entry,))
        return [row[0] for row in rows]

    def purge(self, entry: str) -> int:
        """Delete the indexed documents a revocation entry covers."""
        with self._connect() as conn:
            doc_ids = self._doc_ids(conn, entry)
            for doc_id in doc_ids:
                conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
                conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
        return len(doc_ids)

    def count_documents(self, entry: str) -> int:
        """Count indexed documents a revocation entry covers, ignoring the revocation filter."""
        if not self._path.exists():
            return 0
        with self._connect() as conn:
            return len(self._doc_ids(conn, entry))

    # -- reading ----------------------------------------------------------

    def ledgers(self, *, now: datetime | None = None) -> dict[str, CoverageLedger]:
        """Coverage ledger per configured root, with snapshot age."""
        result: dict[str, CoverageLedger] = {}
        with self._connect() as conn:
            for root in self._config.roots:
                row = conn.execute(
                    "SELECT root_path, host, snapshot_at, source_offline, discovered, indexed, excluded, failed "
                    "FROM roots WHERE root_id = ?",
                    (root.root_id,),
                ).fetchone()
                rebound = row is not None and (
                    row[0] != str(root.path.expanduser().resolve()) or row[1] != self._config.host
                )
                if row is None or rebound:
                    # Never indexed, or the root id now names another directory or host.
                    result[root.root_id] = CoverageLedger(
                        root_id=root.root_id,
                        root_path=str(root.path.expanduser()),
                        host=self._config.host,
                        snapshot_at=None,
                        source_offline=not root.path.expanduser().is_dir(),
                        discovered=0,
                        indexed=0,
                        excluded_by_rule=0,
                        failed_with_reason=0,
                    )
                    continue
                reasons: dict[str, dict[str, int]] = {"excluded_by_rule": {}, "failed_with_reason": {}}
                for outcome, reason, count in conn.execute(
                    "SELECT outcome, reason, COUNT(*) FROM entries WHERE root_id = ? AND outcome != 'indexed' "
                    "GROUP BY outcome, reason ORDER BY reason",
                    (root.root_id,),
                ):
                    reasons[outcome][reason or "unspecified"] = count
                ledger = CoverageLedger(
                    root_id=root.root_id,
                    root_path=row[0],
                    host=row[1],
                    snapshot_at=row[2],
                    source_offline=bool(row[3]) or not root.path.expanduser().is_dir(),
                    discovered=row[4],
                    indexed=row[5],
                    excluded_by_rule=row[6],
                    failed_with_reason=row[7],
                    excluded_by_reason=reasons["excluded_by_rule"],
                    failed_by_reason=reasons["failed_with_reason"],
                )
                result[root.root_id] = ledger.with_age(now)
        return result

    def entry_outcomes(self, root_id: str) -> dict[str, tuple[str, str | None]]:
        with self._connect() as conn:
            return {
                rel: (outcome, reason)
                for rel, outcome, reason in conn.execute(
                    "SELECT rel_path, outcome, reason FROM entries WHERE root_id = ?", (root_id,)
                )
            }

    def _readable(self, source_id: str, root_id: str, rel_path: str, indexed_root: str, indexed_host: str) -> bool:
        """Reapply revocation, the configured roots and the personal-repo opt-in at read time.

        A row is readable only while its root id still names the directory and
        host it was indexed from.
        """
        if self._revoked(source_id):
            return False
        root = next((r for r in self._config.roots if r.root_id == root_id), None)
        if root is None or indexed_host != self._config.host:
            return False
        root_path = root.path.expanduser().resolve()
        if str(root_path) != indexed_root:
            return False
        path = root_path / rel_path
        return not any(repo == path or repo in path.parents for repo in self._personal - self._opt_in)

    def get_document(self, source_id: str) -> DiskDocument | None:
        """Return the indexed snapshot of one document (for span verification)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT d.source_id, d.revision, d.content, d.root_id, d.rel_path, r.root_path, r.host "
                "FROM documents d JOIN roots r ON r.root_id = d.root_id WHERE d.source_id = ?",
                (source_id,),
            ).fetchone()
        if row is None or not self._readable(row[0], row[3], row[4], row[5], row[6]):
            return None
        return DiskDocument(row[0], row[1], row[2])

    def search(self, query: str, *, limit: int = 10) -> list[DiskHit]:
        """Rank verbatim chunks by reciprocal rank fusion of word and trigram matches."""
        word_q = _fts_query(query, 1)
        tri_q = _fts_query(query, 3)
        if word_q is None:
            return []
        configured = [root.root_id for root in self._config.roots]
        marks = ",".join("?" for _ in configured) or "''"
        scores: dict[int, float] = {}
        with self._connect() as conn:
            for table, fts_query in (("chunks_fts", word_q), ("chunks_tri", tri_q)):
                if fts_query is None:
                    continue
                rows = conn.execute(
                    f"SELECT rowid FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table}) LIMIT ?",
                    (fts_query, limit * 5),
                ).fetchall()
                for rank, (rowid,) in enumerate(rows):
                    scores[rowid] = scores.get(rowid, 0.0) + 1.0 / (_RRF_K + rank + 1)
            if not scores:
                return []
            ids = list(scores)
            id_marks = ",".join("?" for _ in ids)
            rows = conn.execute(
                "SELECT c.chunk_id, d.source_id, d.root_id, d.rel_path, d.revision, c.start_char, c.end_char, "
                "c.start_line, c.end_line, c.text, r.snapshot_at, r.source_offline, r.root_path, r.host "
                "FROM chunks c JOIN documents d ON d.doc_id = c.doc_id JOIN roots r ON r.root_id = d.root_id "
                f"WHERE c.chunk_id IN ({id_marks}) AND d.root_id IN ({marks})",
                [*ids, *configured],
            ).fetchall()
        hits = [
            DiskHit(
                source_id=row[1],
                root_id=row[2],
                rel_path=row[3],
                revision=row[4],
                location=f"{row[3]}#L{row[7]}-L{row[8]}",
                start_char=row[5],
                end_char=row[6],
                start_line=row[7],
                end_line=row[8],
                text=row[9],
                snapshot_at=row[10],
                source_offline=bool(row[11]),
            )
            for row in sorted(rows, key=lambda r: (-scores[r[0]], r[0]))
            if self._readable(row[1], row[2], row[3], row[12], row[13])
        ]
        return hits[:limit]


def _like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
