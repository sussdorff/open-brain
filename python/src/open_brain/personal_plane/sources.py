"""Read-only evidence source adapters for OpenBrain, Paperless-ngx and local disk.

Each adapter returns verbatim spans in the uniform envelope item shape and a
source status; none of them writes to its source or calls an embedding API.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from open_brain.personal_plane.disk_index import DiskIndex
from open_brain.personal_plane.envelope import EvidenceItem, EvidenceSpan, SourceStatus
from open_brain.personal_plane.state import PlaneState

_PAPERLESS_TIMEOUT_SECONDS = 10.0
_SPAN_WIDTH = 600


@dataclass(frozen=True)
class SourceResult:
    items: tuple[EvidenceItem, ...]
    status: SourceStatus


class EvidenceSource(Protocol):
    kind: str
    name: str

    async def search(self, query: str, limit: int) -> SourceResult: ...

    async def fetch(self, source_id: str, revision: str) -> str | None:
        """Full source text at ``revision`` (for span verification), or None."""
        ...


def best_window(content: str, query: str, width: int = _SPAN_WIDTH) -> tuple[int, int]:
    """Verbatim window around the first occurrence of the longest query term."""
    lowered = content.lower()
    terms = sorted({t for t in re.findall(r"\w+", query.lower()) if len(t) >= 3}, key=len, reverse=True)
    position = next((p for p in (lowered.find(t) for t in terms) if p >= 0), 0)
    start = max(0, position - width // 3)
    end = min(len(content), start + width)
    return start, end


class DiskEvidenceSource:
    kind = "disk"

    def __init__(self, index: DiskIndex, *, name: str | None = None) -> None:
        self._index = index
        self.name = name or f"disk@{index.config.host}"

    @property
    def policy_fingerprint(self) -> str:
        return f"disk:{self._index.policy_fingerprint}"

    def _status(self) -> SourceStatus:
        if not self._index.config.index_path.expanduser().exists():
            return SourceStatus(self.kind, self.name, "offline", source_offline=True, detail="index unavailable")
        ledgers = list(self._index.ledgers().values())
        offline = [ledger for ledger in ledgers if ledger.source_offline]
        dated = [ledger for ledger in ledgers if ledger.snapshot_at]
        oldest = min(dated, key=lambda ledger: ledger.snapshot_at or "") if dated else None
        return SourceStatus(
            self.kind,
            self.name,
            "ok",
            snapshot_at=oldest.snapshot_at if oldest else None,
            snapshot_age_seconds=oldest.snapshot_age_seconds if oldest else None,
            source_offline=bool(offline),
            detail=", ".join(f"root {ledger.root_id} offline" for ledger in offline) or None,
        )

    def _search_sync(self, query: str, limit: int) -> SourceResult:
        status = self._status()
        if status.status != "ok":
            return SourceResult((), status)
        items = tuple(
            EvidenceItem(
                source_kind=self.kind,
                source_id=hit.source_id,
                revision=hit.revision,
                location=hit.location,
                span=EvidenceSpan(text=hit.text, start_char=hit.start_char, end_char=hit.end_char),
                title=hit.rel_path,
                observed_at=hit.snapshot_at,
            )
            for hit in self._index.search(query, limit=limit)
        )
        return SourceResult(items, status)

    async def search(self, query: str, limit: int) -> SourceResult:
        return await asyncio.to_thread(self._search_sync, query, limit)

    async def fetch(self, source_id: str, revision: str) -> str | None:
        if not self._index.config.index_path.expanduser().exists():
            return None
        document = await asyncio.to_thread(self._index.get_document, source_id)
        if document is None or document.revision != revision:
            return None
        return document.content


def paperless_revision(payload: dict[str, Any], content: str) -> str:
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return f"modified={payload.get('modified') or 'unknown'};sha256={digest}"


class PaperlessEvidenceSource:
    """Full-text search over Paperless-ngx with GET requests only.

    Paperless keeps only the latest OCR text. Every revision this adapter sees
    is recorded in the plane state, so citations stay verifiable from the
    adoption date forward; older revisions cannot be reconstructed.
    """

    kind = "paperless"

    def __init__(
        self,
        base_url: str | None,
        api_token: str | None,
        *,
        http_client: httpx.AsyncClient | None = None,
        state: PlaneState | None = None,
        name: str = "paperless",
    ) -> None:
        self._base_url = (base_url or "").strip().rstrip("/")
        self._token = (api_token or "").strip()
        self._client = http_client
        self._state = state
        self.name = name
        self._instance = urlparse(self._base_url).hostname or "unknown"

    def source_id(self, document_id: int) -> str:
        return f"paperless:{self._instance}:{document_id}"

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        headers = {"Authorization": f"Token {self._token}", "Accept": "application/json"}
        url = f"{self._base_url}{path}"
        if self._client is not None:
            return await self._client.get(url, params=params, headers=headers, timeout=_PAPERLESS_TIMEOUT_SECONDS)
        async with httpx.AsyncClient(timeout=_PAPERLESS_TIMEOUT_SECONDS) as client:
            return await client.get(url, params=params, headers=headers)

    def _status(self, state: str, detail: str | None = None) -> SourceStatus:
        return SourceStatus(self.kind, self.name, state, source_offline=state == "offline", detail=detail)  # type: ignore[arg-type]

    async def search(self, query: str, limit: int) -> SourceResult:
        if not self._base_url or not self._token:
            return SourceResult((), self._status("not_configured"))
        try:
            response = await self._get("/api/documents/", {"query": query, "page_size": limit})
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return SourceResult((), self._status("offline", exc.__class__.__name__))
        if response.status_code != 200:
            return SourceResult((), self._status("error", f"HTTP {response.status_code}"))
        try:
            payload = response.json()
        except ValueError:
            return SourceResult((), self._status("error", "invalid JSON"))
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            return SourceResult((), self._status("error", "no results list"))
        items: list[EvidenceItem] = []
        for doc in results[:limit]:
            if not isinstance(doc, dict) or not isinstance(doc.get("id"), int) or not isinstance(doc.get("content"), str):
                continue
            content = doc["content"]
            if not content.strip():
                continue
            revision = paperless_revision(doc, content)
            source_id = self.source_id(doc["id"])
            if self._state is not None:
                self._state.record_snapshot(source_id, revision, content)
            start, end = best_window(content, query)
            items.append(
                EvidenceItem(
                    source_kind=self.kind,
                    source_id=source_id,
                    revision=revision,
                    location=f"document/{doc['id']}#chars={start}-{end}",
                    span=EvidenceSpan(text=content[start:end], start_char=start, end_char=end),
                    title=str(doc.get("title")) if doc.get("title") is not None else None,
                    observed_at=str(doc.get("created")) if doc.get("created") else None,
                )
            )
        return SourceResult(tuple(items), self._status("ok"))

    async def fetch(self, source_id: str, revision: str) -> str | None:
        if self._state is not None:
            if self._state.is_revoked(source_id):
                return None
            snapshot = self._state.snapshot(source_id, revision)
            if snapshot is not None:
                return snapshot
        prefix = f"paperless:{self._instance}:"
        if not source_id.startswith(prefix) or not self._base_url or not self._token:
            return None
        try:
            response = await self._get(f"/api/documents/{int(source_id[len(prefix):])}/")
        except (ValueError, httpx.TimeoutException, httpx.TransportError):
            return None
        if response.status_code != 200:
            return None
        doc = response.json()
        content = doc.get("content") if isinstance(doc, dict) else None
        if not isinstance(content, str) or paperless_revision(doc, content) != revision:
            return None
        return content


_READ_ONLY_SEARCH = {"rerank": False, "track_retrieval": False}


class OpenBrainSideEffectError(RuntimeError):
    """The server did not confirm a search without reranking and recall writes."""


def read_only_results(data: Any) -> list[dict[str, Any]]:
    """Accept search results only when the server confirms rerank and recall tracking were off.

    A server without these switches would send candidate memory text to the
    reranker before the plane can apply revocation, and write recall state.
    """
    if not isinstance(data, dict) or data.get("side_effects") != _READ_ONLY_SEARCH:
        raise OpenBrainSideEffectError("Open Brain search did not confirm rerank=false and track_retrieval=false")
    return list(data.get("results", []))


SearchFn = Callable[[str, int], Awaitable[list[dict[str, Any]]]]
FetchFn = Callable[[list[int]], Awaitable[list[dict[str, Any]]]]


def _memory_revision(memory: dict[str, Any]) -> str:
    return str(memory.get("updated_at") or memory.get("created_at") or "unknown")


class OpenBrainEvidenceSource:
    """OpenBrain memories through its read tools (`search`, `get_observations`)."""

    kind = "openbrain"

    def __init__(
        self,
        *,
        search: SearchFn,
        fetch: FetchFn,
        name: str = "openbrain",
        revoked: Callable[[str], bool] | None = None,
    ) -> None:
        self._search = search
        self._fetch = fetch
        self.name = name
        self._revoked = revoked or (lambda _source_id: False)

    @classmethod
    def from_mcp_client(cls, *, revoked: Callable[[str], bool] | None = None) -> OpenBrainEvidenceSource:
        """Use the `ob` CLI's MCP client credentials (read tools only)."""
        from open_brain.cli.client import call_tool

        async def search(query: str, limit: int) -> list[dict[str, Any]]:
            raw = await call_tool("search", {"query": query, "limit": limit, **_READ_ONLY_SEARCH})
            data = json.loads(raw) if isinstance(raw, str) else raw
            return read_only_results(data)

        async def fetch(ids: list[int]) -> list[dict[str, Any]]:
            raw = await call_tool("get_observations", {"ids": ids, "track_retrieval": False})
            data = json.loads(raw) if isinstance(raw, str) else raw
            return list(data) if isinstance(data, list) else []

        return cls(search=search, fetch=fetch, revoked=revoked)

    async def search(self, query: str, limit: int) -> SourceResult:
        try:
            memories = await self._search(query, limit)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return SourceResult((), SourceStatus(self.kind, self.name, "offline", source_offline=True, detail=exc.__class__.__name__))
        except Exception as exc:  # noqa: BLE001 - one failing source must not sink the others
            return SourceResult((), SourceStatus(self.kind, self.name, "error", detail=exc.__class__.__name__))
        items = []
        for memory in memories:
            content = memory.get("content")
            if not isinstance(memory.get("id"), int) or not isinstance(content, str) or not content:
                continue
            items.append(
                EvidenceItem(
                    source_kind=self.kind,
                    source_id=f"openbrain:memory:{memory['id']}",
                    revision=_memory_revision(memory),
                    location=f"memory/{memory['id']}",
                    span=EvidenceSpan(text=content, start_char=0, end_char=len(content)),
                    title=memory.get("title"),
                    observed_at=str(memory.get("created_at")) if memory.get("created_at") else None,
                )
            )
        return SourceResult(tuple(items), SourceStatus(self.kind, self.name, "ok"))

    async def fetch(self, source_id: str, revision: str) -> str | None:
        prefix = "openbrain:memory:"
        if not source_id.startswith(prefix) or self._revoked(source_id):
            return None
        try:
            memories = await self._fetch([int(source_id[len(prefix):])])
        except Exception:  # noqa: BLE001 - verification treats an unreachable source as unverifiable
            return None
        for memory in memories:
            if _memory_revision(memory) == revision and isinstance(memory.get("content"), str):
                return memory["content"]
        return None
