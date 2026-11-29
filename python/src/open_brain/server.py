"""FastAPI + MCPServer with OAuth 2.1 middleware."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import json
import logging
import re
import secrets
import time
import uuid
from collections import deque
from dataclasses import asdict
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg
import asyncpg.exceptions
import httpx

from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.transport_security import TransportSecuritySettings

from starlette.middleware.base import BaseHTTPMiddleware

from open_brain.auth.provider import get_provider
from open_brain.auth.tokens import verify_token
from open_brain.config import get_config
from open_brain.data_layer.interface import (
    ApprovedCanonicalEntityUpdateParams,
    CaptureTransitionParams,
    CompactParams,
    DecayParams,
    DeleteParams,
    LIFECYCLE_POLICY_VERSION,
    LifecycleActionQueryParams,
    LifecycleActionStateParams,
    MaterializeParams,
    Memory,
    OriginProvenanceValidationError,
    RefineParams,
    SaveMemoryParams,
    SearchParams,
    TimelineParams,
    TriageParams,
    UpdateMemoryParams,
    VALID_LINK_TYPES,
    canonical_entity_identity,
    paperless_reference_binary_keys,
    validate_domain_metadata,
    validate_origin_provenance,
)
from open_brain.epistemic_provenance import (
    EpistemicProvenanceValidationError,
    ensure_epistemic_provenance,
)
from open_brain.capture_router import (
    canonical_type_for_capture_template,
    classify_and_extract,
    normalize_memory_type,
)
from open_brain.data_layer.personal_knowledge_vocabulary import (
    CANONICAL_PERSONAL_KNOWLEDGE_TYPES,
)
from open_brain.ingest import metrics as ingest_metrics
from open_brain.data_layer.llm import LlmMessage, llm_complete
from open_brain.paperless import PaperlessClient
from open_brain.people.merge import (
    do_merge as merge_people_records,
    list_persons_payload,
    run_dry_run as dry_run_people_merge,
)
from open_brain.session_learning_runs import (
    get_session_learning_run as _get_session_learning_run,
    start_session_learning_run as _start_session_learning_run,
)
from open_brain.session_learning_reviews import (
    LearningReviewParams,
    record_session_learning_review as _record_session_learning_review,
)
from open_brain.utils import parse_llm_json
from open_brain.data_layer.postgres import PostgresDataLayer, close_pool, get_pool
from open_brain.digest import generate_daily_review, generate_weekly_briefing
from open_brain.evolution import (
    analyze_engagement,
    generate_suggestion,
    log_evolution_approval as _log_evolution_approval,
    query_evolution_history,
)
from open_brain.memory_write_judge import (
    judge_memory_write_proposal,
    memory_metadata_from_judged_proposal,
)
from open_brain.session_knowledge import (
    capture_session_knowledge as capture_session_knowledge_op,
)
from open_brain.memory_promotion import (
    PromotionAttemptParams,
    PromotionError,
    attempt_memory_promotion,
    fetch_promotion_projections,
    is_promotion_admin_actor,
    list_memory_promotion_history,
)
from open_brain.retrieval_contract import (
    RetrievalContractValidationError,
    apply_retrieval_contract,
    authorize_memory_write_back,
    resolve_retrieval_contract,
)

logger = logging.getLogger(__name__)

# ContextVar to track the authenticated user ID for the current request
_current_user_id: ContextVar[str | None] = ContextVar("current_user_id", default=None)

# Rate limiter for save_memory / capture: per-user sliding window (max 10 per 60s)
_save_timestamps: dict[str, deque[float]] = {}
_RATE_LIMIT_MAX = 10
_RATE_LIMIT_WINDOW = 60

_MAX_TURNS_TEXT = 8000


async def _reserve_capacity(
    *,
    rate_ops: int,
    daily_slots: int,
    user_key: str | None = None,
) -> str | None:
    """Reserve rate-limit ops and daily row capacity separately (O2-02).

    Rate capacity counts operations (usually 1). Daily capacity counts rows.
    Returns an error JSON string when unavailable; otherwise None.
    """
    if rate_ops <= 0 and daily_slots <= 0:
        return None
    now = time.monotonic()
    key = user_key if user_key is not None else (_current_user_id.get() or "__anonymous__")
    if key not in _save_timestamps:
        _save_timestamps[key] = deque()
    user_timestamps = _save_timestamps[key]
    while user_timestamps and now - user_timestamps[0] > _RATE_LIMIT_WINDOW:
        user_timestamps.popleft()
    if rate_ops > 0 and len(user_timestamps) + rate_ops > _RATE_LIMIT_MAX:
        oldest = user_timestamps[0] if user_timestamps else now
        retry_in = int(_RATE_LIMIT_WINDOW - (now - oldest)) + 1
        return json.dumps({
            "error": "rate_limit_exceeded",
            "message": (
                f"Rate limit exceeded: {_RATE_LIMIT_MAX} saves/{_RATE_LIMIT_WINDOW}s. "
                f"Try again in {retry_in} seconds."
            ),
        })

    config = get_config()
    if daily_slots > 0 and config.MAX_MEMORIES_PER_DAY > 0:
        pool = await get_pool()
        async with pool.acquire() as conn:
            today_count = await conn.fetchval(
                "SELECT COUNT(*)::int FROM memories WHERE created_at >= CURRENT_DATE"
            ) or 0
        if today_count + daily_slots > config.MAX_MEMORIES_PER_DAY:
            return json.dumps({
                "error": "daily_limit_exceeded",
                "message": (
                    f"Daily memory limit of {config.MAX_MEMORIES_PER_DAY} exceeded. "
                    f"{today_count} memories saved today."
                ),
            })

    for _ in range(max(rate_ops, 0)):
        user_timestamps.append(now)
    return None


async def reserve_write_capacity(*, slots: int = 1, user_key: str | None = None) -> str | None:
    """Reserve capacity for a single save_memory write (1 rate op + ``slots`` rows)."""
    if slots <= 0:
        return None
    return await _reserve_capacity(rate_ops=1, daily_slots=slots, user_key=user_key)


async def reserve_capture_capacity(
    *, daily_slots: int, user_key: str | None = None
) -> str | None:
    """Reserve capacity for one capture operation (1 rate op + ``daily_slots`` rows)."""
    if daily_slots <= 0:
        return None
    return await _reserve_capacity(
        rate_ops=1, daily_slots=daily_slots, user_key=user_key
    )


def release_capture_rate_reservation(*, user_key: str | None = None) -> None:
    """Release one previously reserved rate operation for a zero-write capture.

    Daily capacity is a check only (not a retained counter), so only the rate
    timestamp is popped. Safe no-op when the bucket is empty.
    """
    key = user_key if user_key is not None else (_current_user_id.get() or "__anonymous__")
    timestamps = _save_timestamps.get(key)
    if timestamps:
        timestamps.pop()


def _memory_payload(memory: Memory) -> dict[str, Any]:
    """Serialize Memory for supported read tools."""
    payload = vars(memory).copy()
    identity = canonical_entity_identity(memory)
    if identity is not None:
        payload["canonical_entity"] = identity
    return payload


def _normalize_retrieval_contract_arg(
    retrieval_contract: dict[str, Any] | str | None,
) -> dict[str, Any] | None:
    """Accept a dict or JSON object string for optional retrieval contracts."""
    if retrieval_contract is None:
        return None
    if isinstance(retrieval_contract, str):
        try:
            parsed = json.loads(retrieval_contract)
        except json.JSONDecodeError as exc:
            raise ValueError("retrieval_contract must be a JSON object") from exc
        if not isinstance(parsed, dict):
            raise ValueError("retrieval_contract must be a JSON object")
        return parsed
    if not isinstance(retrieval_contract, dict):
        raise ValueError("retrieval_contract must be a JSON object")
    return retrieval_contract


async def _retrieval_units_payload(
    memories: list[Memory],
    *,
    retrieval_contract: dict[str, Any] | str | None = None,
    work_object: dict[str, Any] | None = None,
    query_project: str | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper: always attach provenance-preserving retrieval units."""
    contract_arg = _normalize_retrieval_contract_arg(retrieval_contract)
    projection = await fetch_promotion_projections([m.id for m in memories])
    result = apply_retrieval_contract(
        memories,
        contract=contract_arg,
        work_object=work_object,
        query_project=query_project,
        promotion_projection=projection,
    )
    return result.to_dict()

# ContextVar to track the OAuth scopes for the current request (Bearer token auth only)
_current_scopes: ContextVar[tuple[str, ...]] = ContextVar("current_scopes", default=())

# ContextVar set to True when the request was authenticated via x-api-key header.
# Token management endpoints accept either admin OAuth scope OR direct API key auth.
_is_api_key_auth: ContextVar[bool] = ContextVar("is_api_key_auth", default=False)

# ContextVar to propagate a unique request_id through all logs within a single tool call.
_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


def logged_tool(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Wrap an MCP tool function with structured logging (start/end/error).

    Emits:
    - tool_start: tool name, arg keys, user_id, request_id
    - tool_end: tool name, duration_ms, status=ok, request_id
    - tool_error: tool name, duration_ms, status=error, request_id (with traceback via exc_info)

    Sets _request_id ContextVar to a fresh UUID for the duration of each call,
    then resets it in the finally block to avoid leaking state across requests.

    NOTE: This wrapper only covers errors that occur inside the tool function body.
    Pydantic argument-validation failures are caught by MCPServer's Tool.run() layer
    *before* this wrapper is invoked.  Those cases are handled by
    ScopedMCPServer.call_tool(), which emits a tool_error log at that level so that
    AK3 coverage is complete.
    """
    @wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        rid = str(uuid.uuid4())
        token = _request_id.set(rid)
        tool_name = fn.__name__
        user_id = _current_user_id.get()
        args_keys = list(kwargs.keys())
        args_text_chars = sum(len(v) for v in kwargs.values() if isinstance(v, str))
        logger.info(
            "tool_start tool=%s args_keys=%s args_text_chars=%d user_id=%s request_id=%s",
            tool_name, args_keys, args_text_chars, user_id, rid,
        )
        t0 = time.monotonic()
        try:
            result = await fn(*args, **kwargs)
            duration_ms = int((time.monotonic() - t0) * 1000)
            logger.info(
                "tool_end tool=%s duration_ms=%d status=ok request_id=%s",
                tool_name, duration_ms, rid,
            )
            return result
        except Exception:
            duration_ms = int((time.monotonic() - t0) * 1000)
            logger.exception(
                "tool_error tool=%s duration_ms=%d status=error request_id=%s",
                tool_name, duration_ms, rid,
            )
            raise
        finally:
            _request_id.reset(token)
    return wrapper

# Evolution tools require the `evolution` OAuth scope
_EVOLUTION_TOOLS: frozenset[str] = frozenset({
    "analyze_session_learnings",
    "get_session_learning_analysis_run",
    "review_session_learning",
    "weekly_briefing",
    "analyze_briefing_engagement",
    "generate_evolution_suggestion",
    "log_evolution_approval",
    "query_evolution_history_tool",
})

# Admin tools require the `admin` OAuth scope (never granted to API keys / URL tokens)
_ADMIN_TOOLS: frozenset[str] = frozenset({
    "promote_memory_authority",
})

# Valid scopes that can be granted to URL tokens
_VALID_URL_TOKEN_SCOPES: frozenset[str] = frozenset({"memory", "evolution"})


_ENTITY_EXTRACTION_PROMPT = """\
Extract named entities from the following text and return ONLY valid JSON (no markdown fences):
{"people": [...], "orgs": [...], "tech": [...], "locations": [...], "dates": [...]}

Rules:
- people: named individuals only
- orgs: companies, organizations, institutions
- tech: programming languages, frameworks, tools, platforms, services
- locations: geographic places, cities, countries, regions
- dates: time references, periods, years
- Use empty arrays if no entities of that type found

Text: """

_ENTITY_KEYS = {"people", "orgs", "tech", "locations", "dates"}

# Strict JSON schema so the provider guarantees a complete, well-formed object
# with exactly these five string-array fields (no truncation, no markdown fences).
_ENTITY_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "entities",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                key: {"type": "array", "items": {"type": "string"}}
                for key in ("people", "orgs", "tech", "locations", "dates")
            },
            "required": ["people", "orgs", "tech", "locations", "dates"],
        },
    },
}


async def _extract_entities(text: str) -> dict:
    """Extract named entities from text using Haiku.

    Args:
        text: The text to extract entities from.

    Returns:
        Dict with keys people, orgs, tech, locations, dates (lists of strings).
        Returns empty dict on failure or empty text.

    Trust boundary: text is assumed to be user-controlled input.
    Not suitable for multi-tenant use without content isolation.
    """
    if not text or not text.strip():
        return {}
    try:
        response = await llm_complete(
            messages=[LlmMessage(role="user", content=_ENTITY_EXTRACTION_PROMPT + text)],
            response_format=_ENTITY_RESPONSE_FORMAT,
            disable_reasoning=True,
        )
        parsed = parse_llm_json(response)
        # Filter to expected keys only; strip non-string items from lists (prevents hallucinated keys/values)
        entities = {}
        for k, v in parsed.items():
            if k in _ENTITY_KEYS and isinstance(v, list):
                filtered = [item for item in v if isinstance(item, str)]
                if filtered:
                    entities[k] = filtered
        return entities
    except Exception:
        logger.warning("Entity extraction failed — continuing without entities", exc_info=True)
        return {}


class ScopeDeniedError(PermissionError):
    """Raised when the current OAuth caller lacks a required scope.

    Subclasses PermissionError for broad except compatibility, but carries
    a clearer semantic than the stdlib PermissionError (which is filesystem-oriented).
    """


def _require_scope(scope: str) -> None:
    """Raise ScopeDeniedError if the current caller lacks the required OAuth scope.

    Args:
        scope: The scope name that must be present in _current_scopes.

    Raises:
        ScopeDeniedError: If the required scope is not in the current request's scopes.
    """
    if scope not in _current_scopes.get():
        raise ScopeDeniedError(
            f"Scope '{scope}' required"
        )


class ScopedMCPServer(MCPServer):
    """MCPServer subclass that filters tool list based on OAuth scopes in current context.

    Tools in _EVOLUTION_TOOLS are only listed when the caller has the 'evolution' scope.
    Tools in _ADMIN_TOOLS are only listed when the caller has the 'admin' scope.
    All other tools are always listed (authentication is enforced by BearerAuthMiddleware).
    """

    async def list_tools(self):
        """Return tools filtered by the current request's OAuth scopes."""
        all_tools = await super().list_tools()
        scopes = _current_scopes.get()
        filtered = []
        for tool in all_tools:
            if tool.name in _EVOLUTION_TOOLS and "evolution" not in scopes:
                continue
            if tool.name in _ADMIN_TOOLS:
                # Admin scope alone is insufficient for promotion mutations:
                # require non-API-key auth and PROMOTION_ADMIN_USERS membership.
                if "admin" not in scopes or _is_api_key_auth.get():
                    continue
                if tool.name == "promote_memory_authority" and not is_promotion_admin_actor(
                    _current_user_id.get()
                ):
                    continue
            filtered.append(tool)
        return filtered

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Any, Any] | None = None,
    ) -> Any:
        """Dispatch a tool call and log argument-validation failures.

        MCPServer validates arguments via Pydantic inside Tool.run() *before*
        invoking the registered function.  This means that when validation
        fails the logged_tool wrapper is never reached and no tool_error log
        is emitted.  This override catches those pre-invocation ToolErrors and
        logs them so that AK3 (tool_error on every failed MCP call) is satisfied
        for the full call path.
        """
        t0 = time.monotonic()
        try:
            return await super().call_tool(name, arguments, context)
        except Exception:
            duration_ms = int((time.monotonic() - t0) * 1000)
            user_id = _current_user_id.get()
            rid = _request_id.get()
            logger.exception(
                "tool_error tool=%s duration_ms=%d status=error request_id=%s user_id=%s"
                " (pre-invocation: argument validation or dispatch failure)",
                name, duration_ms, rid, user_id,
            )
            raise


# MCP server (ScopedMCPServer for scope-gated tool listing)
_config = get_config()
_host = _config.MCP_SERVER_URL.replace("https://", "").replace("http://", "").rstrip("/")
mcp = ScopedMCPServer(
    "open-brain",
    version="0.29.0",
)

_transport_security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=[_host, f"{_host}:443"],
)

# Server start time — set in lifespan, used for uptime calculation
_server_start_time: datetime | None = None

# Shared data layer instance
_dl: PostgresDataLayer | None = None


def get_dl() -> PostgresDataLayer:
    """Return the shared PostgresDataLayer instance."""
    global _dl
    if _dl is None:
        _dl = PostgresDataLayer()
    return _dl


# ─── MCP Tools ───────────────────────────────────────────────────────────────

@mcp.tool(
    description=(
        "3-LAYER WORKFLOW (ALWAYS FOLLOW):\n"
        "1. search(query) -> Get index with IDs (~50-100 tokens/result)\n"
        "2. timeline(anchor=ID) -> Get context around interesting results\n"
        "3. get_observations([IDs]) -> Fetch full details ONLY for filtered IDs\n"
        "NEVER fetch full details without filtering first. 10x token savings."
    )
)
@logged_tool
async def __IMPORTANT() -> str:  # noqa: N802
    """Workflow reminder tool."""
    return "This is a workflow reminder tool. Use search -> timeline -> get_observations for efficient memory access."


@mcp.tool(
    description="Step 1: Search memory (hybrid: vector + FTS). Returns index with IDs. "
    "Browse mode: omit query (or use '*') to list memories with filters only. "
    "Params: query, limit, project, type, obs_type, dateStart, dateEnd, offset, orderBy, "
    "filePath, metadata_filter, capture_status, author, retrieval_contract (optional "
    "retrieval-contract.v1 object or {profile, work_object}), work_object (optional), "
    "include_retrieval_units (optional; when true or when retrieval_contract is set, "
    "attach provenance-preserving retrieval units; omitted contract uses compatibility)"
)
@logged_tool
async def search(
    query: str | None = None,
    limit: int | None = None,
    project: str | None = None,
    type: str | None = None,
    obs_type: str | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    offset: int | None = None,
    order_by: str | None = None,
    file_path: str | None = None,
    metadata_filter: dict | None = None,
    capture_status: str | None = None,
    author: str | None = None,
    retrieval_contract: dict | str | None = None,
    work_object: dict | None = None,
    include_retrieval_units: bool = False,
) -> str:
    """Step 1: Hybrid memory search or browse mode."""
    dl = get_dl()
    result = await dl.search(
        SearchParams(
            query=query,
            limit=limit,
            project=project,
            type=type,
            obs_type=obs_type,
            date_start=date_start,
            date_end=date_end,
            offset=offset,
            order_by=order_by,
            file_path=file_path,
            metadata_filter=metadata_filter,
            capture_status=capture_status,
            author=author,
        )
    )
    payload: dict[str, Any] = {
        "total": result.total,
        "results": [_memory_payload(m) for m in result.results],
    }
    # Additive: legacy callers keep {total, results}. Typed units are attached when
    # requested explicitly or when a retrieval contract is supplied.
    if include_retrieval_units or retrieval_contract is not None:
        resolved_work_object = work_object or (
            {"kind": "project", "id": project} if project else None
        )
        try:
            retrieval = await _retrieval_units_payload(
                list(result.results),
                retrieval_contract=retrieval_contract,
                work_object=resolved_work_object,
                query_project=project,
            )
        except (ValueError, RetrievalContractValidationError) as exc:
            code = getattr(exc, "code", "invalid_retrieval_contract")
            return json.dumps({"error": code, "message": str(exc)})
        payload["contract_version"] = retrieval["contract_version"]
        payload["retrieval_contract"] = retrieval["contract"]
        payload["retrieval_units"] = retrieval["units"]
    return json.dumps(payload, default=str)


@mcp.tool(
    description="Step 2: Get context around results. Two modes: "
    "(a) Anchor mode: anchor (observation ID) OR query (finds anchor automatically), shows N memories before/after. "
    "(b) Date window mode: date_start and/or date_end (ISO format), browse memories in that time range. "
    "Params: anchor, query, depth_before, depth_after, project, date_start, date_end"
)
@logged_tool
async def timeline(
    anchor: int | None = None,
    query: str | None = None,
    depth_before: int | None = None,
    depth_after: int | None = None,
    project: str | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
) -> str:
    """Step 2: Anchor-based or date-window timeline context."""
    dl = get_dl()
    result = await dl.timeline(
        TimelineParams(
            anchor=anchor,
            query=query,
            depth_before=depth_before,
            depth_after=depth_after,
            project=project,
            date_start=date_start,
            date_end=date_end,
        )
    )
    return json.dumps(
        {
            "anchor_id": result.anchor_id,
            "results": [_memory_payload(m) for m in result.results],
        },
        default=str,
    )


@mcp.tool(
    description="Step 3: Fetch full details for filtered IDs. By default this "
    "records a retrieval and updates recall priority. Set track_retrieval=false "
    "for side-effect-free inspection. Params: ids (array of observation IDs, "
    "required), track_retrieval (boolean, default true)"
)
@logged_tool
async def get_observations(
    ids: list[int],
    track_retrieval: bool = True,
) -> str:
    """Step 3: Bulk fetch memories, optionally without recall side effects."""
    dl = get_dl()
    memories = await dl.get_observations(
        ids,
        track_retrieval=track_retrieval,
    )
    return json.dumps([_memory_payload(m) for m in memories], default=str)


@mcp.tool(
    description="Resolve a Paperless-ngx document reference. Params: document_id (positive Paperless document id). Returns status, metadata, and retrieval target URLs."
)
@logged_tool
async def resolve_paperless_reference(document_id: int) -> str:
    """Resolve a Paperless document reference for agents."""
    client = PaperlessClient()
    result = await client.resolve_reference(document_id)
    return json.dumps(asdict(result), default=str)


@mcp.tool(
    description="Save a new observation to memory (auto-embeds via Voyage). "
    "project is REQUIRED — use git repo name, folder name, or Claude Desktop project name. If ambiguous, ask the user. "
    "type: check existing types via stats() before inventing new ones. Prefer existing vocabulary "
    "(discovery, change, feature, decision, bugfix, refactor, session_summary). New types are allowed when none fit. "
    f"Canonical personal-knowledge types: {', '.join(CANONICAL_PERSONAL_KNOWLEDGE_TYPES)}. "
    "text: PRIMARY content — put the main substance here. Required. Gets embedded and full-text searched. "
    "Do NOT leave text minimal while putting all substance in narrative. "
    "title: short headline (1 line). subtitle: secondary label, tags, or category hint. "
    "narrative: optional prose context or reasoning that SUPPLEMENTS text (also embedded). Use for background story or 'why'. "
    "session_ref: optional stable identifier (e.g. an issue ref such as 'cognovis/open-brain#4' or 'session-YYYY-MM-DD'). When type='session_summary' "
    "and session_ref is set, re-calling with the same session_ref updates the existing memory instead of inserting a duplicate. "
    "is_test: set to true to skip persistence (returns mock response, useful for integration tests). "
    "DOMAIN SCHEMAS — structured metadata by type: "
    "event: {when (ISO datetime, required), who: [str], where: str, recurrence: str}. "
    "person: {name: str, org: str, role: str, relationship: str, last_contact: ISO datetime}. "
    "meeting: {attendees: [str], topic: str, key_points: [str], action_items: [str], date: ISO datetime}. "
    "decision: {what: str, context: str, owner: str, alternatives: [str], rationale: str}. "
    "household: {category: str, item: str, location: str, details: str, warranty_expiry: ISO datetime}. "
    "project: {name: str, status: str, owner: str, goals: [str], next_actions: [str], repository: str, due_date: ISO datetime}. "
    "resource: {title: str, url: str, source_type: str, author: str, summary: str, published_at: ISO datetime}. "
    "concept: {name: str, domain: str, summary: str, related_concepts: [str]}. "
    "journal: {entry_date: ISO datetime, mood: str, themes: [str], reflection: str}. "
    "correspondence: {with: [str], channel: str, direction: str, subject: str, summary: str, occurred_at: ISO datetime, follow_up_needed: bool}. "
    "prompt: {purpose: str, prompt_text: str, target_model: str, variables: [str], constraints: [str], last_used_at: ISO datetime}. "
    "paperless_reference: {document_id: int, instance: str, title: str, added: ISO datetime}. "
    "ISO datetime format: 'YYYY-MM-DDTHH:MM:SS' (e.g. '2026-04-15T10:00:00'). "
    "Invalid or missing required datetime fields produce a warning in the response but still save the memory. "
    "provenance: required origin object {producer, source_ref}; source_ref must be namespaced. "
    "Params: text (required), type, project, title, subtitle, narrative, session_ref, is_test, metadata, provenance, importance, dedup_mode, proposal, retrieval_contract. "
    "importance: optional retention class (critical|high|medium|low, default medium). "
    "dedup_mode: 'skip' (default) or 'merge' — if 'merge', returns existing id when vector similarity >= DEDUP_THRESHOLD instead of inserting. "
    "proposal: optional seven-field memory-write proposal; when supplied, the Memory-Write Judge must ALLOW it before persistence. "
    "retrieval_contract: optional retrieval-contract.v1 object; when supplied, write-back permissions are enforced before persistence. Omitted preserves current write behavior."
)
@logged_tool
async def save_memory(
    text: str,
    type: str | None = None,
    project: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    narrative: str | None = None,
    session_ref: str | None = None,
    is_test: bool = False,
    metadata: dict | None = None,
    provenance: dict | None = None,
    importance: str = "medium",
    dedup_mode: str = "skip",
    proposal: dict | None = None,
    retrieval_contract: dict | str | None = None,
) -> str:
    """Save a new memory entry."""
    if is_test:
        return json.dumps({"id": -1, "message": "Test artifact — not persisted"})

    try:
        canonical_provenance = validate_origin_provenance(provenance)
    except OriginProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})

    if dedup_mode not in ("skip", "merge"):
        return json.dumps({"error": "invalid_dedup_mode", "message": f"dedup_mode must be 'skip' or 'merge', got: {dedup_mode!r}"})

    try:
        contract_arg = _normalize_retrieval_contract_arg(retrieval_contract)
        resolved_write_contract = (
            resolve_retrieval_contract(
                contract_arg,
                work_object={"kind": "project", "id": project}
                if project
                else None,
            )
            if contract_arg is not None
            else None
        )
        authorize_memory_write_back(
            resolved_write_contract,
            proposal=proposal,
        )
    except (ValueError, RetrievalContractValidationError) as exc:
        code = getattr(exc, "code", "invalid_retrieval_contract")
        return json.dumps({"error": code, "message": str(exc)})

    allow_instruction = False
    if proposal is not None:
        judge_outcome = judge_memory_write_proposal(proposal)
        if judge_outcome.decision != "ALLOW":
            return json.dumps({
                "error": "memory_write_judge_rejected",
                "message": judge_outcome.reason,
                "judge": judge_outcome.to_payload(),
            })
        metadata = {
            **(metadata or {}),
            **memory_metadata_from_judged_proposal(proposal, judge_outcome),
        }
        allow_instruction = True

    try:
        metadata = ensure_epistemic_provenance(
            metadata,
            allow_instruction=allow_instruction,
        )
    except EpistemicProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})

    # ── AC3 hard invariant: never persist referenced document binaries ─────────
    # paperless_reference metadata may only carry identity/provenance. A binary
    # payload key (bytes/base64/content/data/attachment) is rejected outright —
    # not merely warned — so document bytes can never enter memory tables or exports.
    forbidden_reference_keys = paperless_reference_binary_keys(metadata)
    if forbidden_reference_keys:
        return json.dumps({
            "error": "paperless_reference_binary_payload",
            "message": (
                "paperless_reference must not include document content fields "
                f"{sorted(forbidden_reference_keys)}; store an identity reference only, "
                "not the document binary."
            ),
        })

    # ── Rate limit + daily capacity (shared with capture_session_knowledge) ────
    capacity_error = await reserve_write_capacity(slots=1)
    if capacity_error is not None:
        return capacity_error

    dl = get_dl()
    user_id = _current_user_id.get()

    # classify_and_extract handles bypass conditions internally (returns existing_metadata
    # unchanged when capture_template already set or type=session_summary).
    # Entity extraction is skipped when "entities" key already present in metadata.
    has_entities = isinstance(metadata, dict) and "entities" in metadata
    # Pre-structured captures already carry a caller-supplied capture_template;
    # their domain validation runs against the caller type/metadata only (AC3).
    has_caller_template = isinstance(metadata, dict) and "capture_template" in metadata
    normalized_type = normalize_memory_type(type, existing_metadata=metadata)

    save_params = SaveMemoryParams(
        text=text,
        type=normalized_type,
        project=project,
        title=title,
        subtitle=subtitle,
        narrative=narrative,
        session_ref=session_ref,
        metadata=metadata,
        provenance=canonical_provenance,
        user_id=user_id,
        importance=importance,
        dedup_mode=dedup_mode,  # type: ignore[arg-type]
        # Internal signal only — never derived from caller-authored metadata.
        instruction_authorized=allow_instruction,
    )

    # Save first — must know if duplicate before firing expensive LLM calls.
    try:
        result = await dl.save_memory(save_params)
    except OriginProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})
    except EpistemicProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})

    # Skip LLM enrichment entirely for duplicates — no wasted API calls, no update_memory.
    if result.duplicate_of is None:
        # Run classification and entity extraction concurrently (non-duplicate path only).
        classify_coro = classify_and_extract(text, existing_metadata=metadata, memory_type=normalized_type)
        if not has_entities:
            entities_coro = _extract_entities(text)
            entities_result, classification = await asyncio.gather(entities_coro, classify_coro)
        else:
            classification = await classify_coro
            entities_result = {}

        post_save_metadata: dict[str, Any] = {}

        # Add classification metadata (guard: skip if bypass returned metadata unchanged,
        # and only send keys that differ from the original metadata to avoid redundant writes)
        if classification != (metadata or {}):
            post_save_metadata = {k: v for k, v in classification.items() if (metadata or {}).get(k) != v}

        # Add entity extraction results
        if entities_result:
            post_save_metadata["entities"] = entities_result

        # Persist the classified canonical type into the memory's `type` column for
        # raw captures (no caller-supplied capture_template) so type-based retrieval,
        # stats, and the people machinery see the classification instead of it living
        # only in metadata.capture_template. Scoped decision (2026-07-11, see the
        # bead's Design Decision Log):
        #   - Use the raw classifier capture_template string directly for ALL canonical
        #     templates (project, resource, concept, journal, correspondence, prompt,
        #     decision, meeting, event, insight, learning, observation).
        #   - EXCEPT "person_context": an incidental / LLM-inferred person mention must
        #     keep type=observation and must NOT auto-activate the people pipeline, so
        #     it is deliberately NOT routed through canonical_type_for_capture_template()
        #     here (that mapping is only for the domain-metadata *validation* call below).
        #   - Skipped for pre-structured captures (has_caller_template=True) AND for
        #     explicit caller types (normalized_type is not None). Before this bead,
        #     classification never touched the `type` column, so an explicit caller
        #     `type` was always DB-preserved; gating on `normalized_type is None`
        #     restores that invariant — a divergent classifier result must NOT clobber
        #     an explicit caller-supplied type. The classified type-specific metadata is
        #     still written below (only the `type` COLUMN write is skipped here).
        type_to_persist: str | None = None
        if not has_caller_template and normalized_type is None:
            classified_capture_template = (
                classification.get("capture_template")
                if isinstance(classification, dict)
                else None
            )
            if classified_capture_template not in (None, "person_context"):
                type_to_persist = classified_capture_template

        if post_save_metadata:
            try:
                await dl.update_memory(
                    UpdateMemoryParams(
                        id=result.id,
                        type=type_to_persist,
                        metadata=post_save_metadata,
                    )
                )
            except Exception:
                logger.exception("save_memory: post-save metadata update failed (classification/entities)")

    payload: dict = {"id": result.id, "message": result.message}
    if result.duplicate_of is not None:
        payload["duplicate_of"] = result.duplicate_of

    # Domain metadata validation (warns but never blocks save).
    # 1) Caller-supplied type + metadata: covers pre-structured captures (AC3)
    #    and explicit-type captures.
    domain_warnings = validate_domain_metadata(normalized_type, metadata)

    # 2) Classifier-generated output: for raw captures (no caller-supplied
    #    capture_template) the LLM assigns a canonical template and extracts
    #    fields that would otherwise never be validated. Validate the classified
    #    canonical type (normalized: e.g. person_context -> person) against the
    #    extracted fields and merge any new, non-duplicate warnings. Skipped for
    #    pre-structured captures (caller validation already covers them) and for
    #    duplicates (classification is not computed).
    if result.duplicate_of is None and not has_caller_template:
        classified_template = (
            classification.get("capture_template")
            if isinstance(classification, dict)
            else None
        )
        if classified_template:
            classified_type = canonical_type_for_capture_template(classified_template)
            classified_metadata = {**(metadata or {}), **classification}
            for warning in validate_domain_metadata(classified_type, classified_metadata):
                if warning not in domain_warnings:
                    domain_warnings.append(warning)

    if domain_warnings:
        payload["warning"] = "; ".join(domain_warnings)

    return json.dumps(payload)


@mcp.tool(
    description=(
        "Capture structured session knowledge that separates compact observed "
        "execution evidence (what_happened) from durable inferred learnings "
        "(what_was_learned). Decisions are stored as context-specific evidence. "
        "Unfinished work is returned to the producer and never persisted. "
        "Idempotent under actor+producer+source_ref+schema_version; a different "
        "payload under the same identity returns session_knowledge_capture_conflict. "
        "Does not replace legacy session_summary writers during adapter rollout. "
        "Params: capture (required typed request object)."
    )
)
@logged_tool
async def capture_session_knowledge(capture: dict) -> str:
    """Persist a versioned session-knowledge capture through the judge boundary."""
    _require_scope("memory")
    if not isinstance(capture, dict):
        return json.dumps(
            {
                "error": "invalid_capture",
                "message": "capture must be a JSON object",
            }
        )
    from open_brain.session_knowledge import CaptureCapacityError

    actor = _current_user_id.get()
    if not actor:
        return json.dumps(
            {
                "error": "missing_actor",
                "message": "authenticated principal required for session-knowledge capture",
            }
        )

    async def _reserve(*, daily_slots: int) -> str | None:
        return await reserve_capture_capacity(
            daily_slots=daily_slots, user_key=actor
        )

    def _release() -> None:
        release_capture_rate_reservation(user_key=actor)

    dl = get_dl()
    try:
        result = await capture_session_knowledge_op(
            capture,
            data_layer=dl,
            actor=actor,
            capacity_reserve=_reserve,
            capacity_release=_release,
        )
    except CaptureCapacityError as exc:
        return exc.payload
    return json.dumps(result.to_dict())


@mcp.tool(
    description="Update an existing memory by ID. Only provided fields are changed. "
    "Re-embeds automatically if text/title/subtitle/narrative change. "
    "Use to correct, consolidate, or enrich existing memories instead of creating duplicates. "
    "text: PRIMARY content (gets embedded+searched). narrative: supplementary prose context/reasoning. "
    "metadata: JSONB-merged into existing metadata (use to add/update keys without overwriting others). "
    "Params: id (required), text, type, project, title, subtitle, narrative, metadata"
)
@logged_tool
async def update_memory(
    id: int,
    text: str | None = None,
    type: str | None = None,
    project: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    narrative: str | None = None,
    metadata: dict | None = None,
) -> str:
    """Update an existing memory entry."""
    dl = get_dl()
    try:
        result = await dl.update_memory(
            UpdateMemoryParams(
                id=id,
                text=text,
                type=type,
                project=project,
                title=title,
                subtitle=subtitle,
                narrative=narrative,
                metadata=metadata,
            )
        )
    except EpistemicProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})
    except OriginProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})
    return json.dumps({"id": result.id, "message": result.message})


@mcp.tool(
    description="Set capture inbox status for one memory. "
    "capture_status: inbox|processed|dismissed. "
    "lifecycle_status is optional and only changes metadata.status when explicitly provided. "
    "Params: memory_id (required), capture_status (required), lifecycle_status"
)
@logged_tool
async def set_capture_status(
    memory_id: int,
    capture_status: str,
    lifecycle_status: str | None = None,
) -> str:
    """Set capture inbox status without changing lifecycle status by default."""
    dl = get_dl()
    result = await dl.set_capture_status(
        CaptureTransitionParams(
            memory_id=memory_id,
            capture_status=capture_status,
            lifecycle_status=lifecycle_status,
        )
    )
    return json.dumps({"id": result.id, "message": result.message})


@mcp.tool(
    description="Explicitly approved canonical entity update or soft archive. "
    "This is the sanctioned maintenance path for protected canonical entities and appends audit metadata. "
    "operation: update or archive. Archive sets metadata.status='archived' and preserves the memory ID. "
    "Params: id, actor, note, operation, text, type, project, title, subtitle, narrative, metadata"
)
@logged_tool
async def approved_canonical_entity_update(
    id: int,
    actor: str,
    note: str,
    operation: str = "update",
    text: str | None = None,
    type: str | None = None,
    project: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    narrative: str | None = None,
    metadata: dict | None = None,
) -> str:
    """Apply an explicitly approved canonical entity update or soft archive."""
    dl = get_dl()
    try:
        result = await dl.approved_update_canonical_entity(
            ApprovedCanonicalEntityUpdateParams(
                id=id,
                actor=actor,
                note=note,
                operation=operation,
                text=text,
                type=type,
                project=project,
                title=title,
                subtitle=subtitle,
                narrative=narrative,
                metadata=metadata,
            )
        )
    except EpistemicProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})
    except OriginProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})
    return json.dumps({"id": result.id, "message": result.message})


@mcp.tool(
    description="Semantic search across memories using vector embeddings. "
    "Params: query (required), limit, project"
)
@logged_tool
async def search_by_concept(
    query: str,
    limit: int | None = None,
    project: str | None = None,
) -> str:
    """Pure vector search by concept."""
    dl = get_dl()
    result = await dl.search_by_concept(query, limit, project)
    return json.dumps(
        {"results": [_memory_payload(m) for m in result["results"]]}, default=str
    )


@mcp.tool(
    description=(
        "Get recent session context. Params: limit, project, retrieval_contract "
        "(optional retrieval-contract.v1 object or {profile, work_object}), "
        "include_retrieval_contract (optional; attach constrained contract metadata)"
    )
)
@logged_tool
async def get_context(
    limit: int | None = None,
    project: str | None = None,
    retrieval_contract: dict | str | None = None,
    work_object: dict | None = None,
    include_retrieval_contract: bool = False,
) -> str:
    """Get recent sessions under an optional retrieval contract."""
    dl = get_dl()
    result = await dl.get_context(limit, project)
    payload: dict[str, Any] = (
        dict(result) if isinstance(result, dict) else {"sessions": result}
    )
    if include_retrieval_contract or retrieval_contract is not None:
        try:
            resolved_work_object = work_object or (
                {"kind": "project", "id": project} if project else None
            )
            # Same typed failure contract + project/work-object binding as search.
            retrieval = await _retrieval_units_payload(
                [],
                retrieval_contract=retrieval_contract,
                work_object=resolved_work_object,
                query_project=project,
            )
        except (ValueError, RetrievalContractValidationError) as exc:
            code = getattr(exc, "code", "invalid_retrieval_contract")
            return json.dumps({"error": code, "message": str(exc)})
        payload["contract_version"] = retrieval["contract_version"]
        payload["retrieval_contract"] = retrieval["contract"]
        # Session listings never carry high authority.
        payload["high_authority_units"] = []
    return json.dumps(payload, default=str)


@mcp.tool(
    description=(
        "Get session start wake-up pack under retrieval-contract.v1. "
        "Without retrieval_contract, uses the constrained compatibility profile "
        "(evidence/context only). Params: token_budget (default 500), project, "
        "retrieval_contract (optional), work_object (optional), as_envelope "
        "(default false; when true returns a typed evidence envelope JSON package)"
    )
)
@logged_tool
async def get_wake_up_pack(
    token_budget: int = 500,
    project: str | None = None,
    retrieval_contract: dict | str | None = None,
    work_object: dict | None = None,
    as_envelope: bool = False,
) -> str:
    """Get categorized memory context optimized for session start injection."""
    from open_brain.wake_up import build_wake_up_pack, compile_wake_up_units

    dl = get_dl()
    memories = await dl.get_wake_up_memories(project=project)
    resolved_work_object = work_object or {
        "kind": "project",
        "id": project or "wake-up",
    }
    contract_arg = _normalize_retrieval_contract_arg(retrieval_contract)
    projection = await fetch_promotion_projections([m.id for m in memories])
    markdown = build_wake_up_pack(
        memories,
        token_budget,
        retrieval_contract=contract_arg,
        work_object=resolved_work_object,
        promotion_projection=projection,
    )
    if not as_envelope and contract_arg is None:
        # Additive compatibility: legacy callers still receive markdown text.
        return markdown

    compiled = compile_wake_up_units(
        memories,
        retrieval_contract=contract_arg,
        work_object=resolved_work_object,
        promotion_projection=projection,
    )
    envelope = build_wake_up_pack(
        memories,
        token_budget,
        retrieval_contract=contract_arg,
        work_object=resolved_work_object,
        as_envelope=True,
        promotion_projection=projection,
    )
    return json.dumps(
        {
            "contract_version": compiled.contract_version,
            "retrieval_contract": compiled.contract.to_dict(),
            "retrieval_units": [unit.to_dict() for unit in compiled.units],
            "high_authority_units": [
                unit.to_dict()
                for unit in compiled.units
                if unit.effective_influence
                in {"identity", "constraint", "policy", "system_instruction"}
            ],
            "envelope": envelope,
            "markdown_compat": markdown,
        },
        default=str,
    )


@mcp.tool(description="Get database statistics (memory count, sessions, DB size, type taxonomy with counts)")
@logged_tool
async def stats() -> str:
    """Get DB statistics."""
    dl = get_dl()
    result = await dl.stats()
    return json.dumps(result, default=str)


@mcp.tool(
    description=(
        "Manually inspect canonical origin-provenance coverage. This report is read-only: "
        "it does not run migrations, recall memories, update usage, or backfill metadata."
    )
)
async def origin_provenance_report() -> str:
    """Return provenance coverage cohorts without changing the store."""
    dl = get_dl()
    result = await dl.origin_provenance_report()
    return json.dumps(result, default=str)


@mcp.tool(
    description=(
        "Manually inspect epistemic provenance coverage. Separate from origin lineage: "
        "reports labeled/unlabeled/partial/ambiguous cohorts without migrations or writes."
    )
)
async def epistemic_provenance_report() -> str:
    """Return epistemic provenance coverage cohorts without changing the store."""
    dl = get_dl()
    result = await dl.epistemic_provenance_report()
    return json.dumps(result, default=str)


@mcp.tool(
    description=(
        "Conservatively backfill epistemic provenance on unlabeled memories. "
        "Dry-run by default (apply=false) and may inventory the full cohort. "
        "Apply mode is bounded by limit (default 500, max 1000) and optional after_id "
        "keyset cursor. Ambiguous rows are counted, never silently promoted. "
        "Does not modify canonical origin lineage, never rewrites updated_at, "
        "and never hard-deletes."
    )
)
async def backfill_epistemic_provenance(
    apply: bool = False,
    limit: int | None = None,
    after_id: int | None = None,
) -> str:
    """Dry-run or apply conservative epistemic provenance backfill."""
    dl = get_dl()
    try:
        result = await dl.backfill_epistemic_provenance(
            apply=apply,
            limit=limit,
            after_id=after_id,
        )
    except EpistemicProvenanceValidationError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})
    return json.dumps(result, default=str)


@mcp.tool(
    description=(
        "Promote, dispute, or supersede a memory's epistemic authority. "
        "Requires OAuth admin scope, membership in PROMOTION_ADMIN_USERS, and a "
        "signed promotion grant for every transition (including dispute and "
        "supersession). API keys and URL tokens are denied. Supersession requires "
        "successor_memory_id and creates a supersedes relationship. Every attempt "
        "appends an immutable ledger event."
    )
)
@logged_tool
async def promote_memory_authority(
    memory_id: int,
    target_state: str,
    reason: str,
    evidence_refs: list[str] | None = None,
    promotion_grant: str | None = None,
    successor_memory_id: int | None = None,
    authorization_mode: str = "signed_grant",
    rule_version: str | None = None,
) -> str:
    """Allowlisted-admin epistemic promotion / dispute / supersession mutation."""
    if _is_api_key_auth.get():
        raise ScopeDeniedError(
            "Scope 'admin' required; API keys cannot obtain promotion authority"
        )
    _require_scope("admin")
    actor = _current_user_id.get()
    if not actor:
        raise ScopeDeniedError("Scope 'admin' required; authenticated actor missing")
    if not is_promotion_admin_actor(actor):
        raise ScopeDeniedError(
            "Scope 'admin' required; actor is not in PROMOTION_ADMIN_USERS"
        )
    try:
        params = PromotionAttemptParams(
            memory_id=memory_id,
            target_state=target_state,
            reason=reason,
            evidence_refs=list(evidence_refs or []),
            actor=actor,
            promotion_grant=promotion_grant,
            successor_memory_id=successor_memory_id,
            authorization_mode=authorization_mode,  # type: ignore[arg-type]
            rule_version=rule_version,
        )
        result = await attempt_memory_promotion(params)
    except (PromotionError, ValueError) as exc:
        code = getattr(exc, "code", "invalid_request")
        return json.dumps({"error": code, "message": str(exc)})
    return json.dumps(result.to_dict(), default=str)


@mcp.tool(
    description=(
        "Read-only reconstruction of promotion, dispute, and supersession history "
        "for a memory. Available under ordinary authenticated memory scope."
    )
)
@logged_tool
async def get_memory_promotion_history(memory_id: int) -> str:
    """Return append-only promotion ledger events for one memory."""
    _require_scope("memory")
    try:
        events = await list_memory_promotion_history(memory_id)
    except PromotionError as exc:
        return json.dumps({"error": exc.code, "message": str(exc)})
    return json.dumps({"memory_id": memory_id, "events": events}, default=str)


@mcp.tool(description="Get ingest observability stats: counters for ingests, LLM calls, dedup decisions, relationships, memories written, and ingest durations.")
@logged_tool
async def people_ingest_stats() -> str:
    """Return in-process ingest metrics for all six metric families.

    Returns a JSON-encoded IngestStats dict (pretty-printed, indent=2) with keys:
    ingests_total, llm_calls_total, dedup_decisions_total, relationships_written_total,
    memories_written_total, ingest_duration_seconds — each mapping label→count/list.
    MCP tools always return strings; callers should json.loads() to get the structured dict.
    """
    return json.dumps(asdict(ingest_metrics.get_stats()), indent=2)


# ── People-aware query tools ──────────────────────────────────────────────────


@mcp.tool(
    description=(
        "Return meetings and mentions linked to a person memory, sorted by date desc. "
        "Params: person_id (required), since (optional ISO date string, e.g. '2026-01-01'), "
        "limit (default 20). "
        "Returns list of {memory_id, title, date, link_type}."
    )
)
@logged_tool
async def people_discussed_with(
    person_id: int,
    since: str | None = None,
    limit: int = 20,
) -> str:
    """Return meetings + mentions + interactions linking to person_id."""
    dl = get_dl()
    result = await dl.people_discussed_with(person_id=person_id, since=since, limit=limit)
    return json.dumps(result, default=str)


@mcp.tool(
    description=(
        "Return person memories whose last_contact is older than min_days (or is null), "
        "sorted oldest first. "
        "Params: min_days (default 90), limit (default 50). "
        "Returns list of {memory_id, title, last_contact, days_stale}."
    )
)
@logged_tool
async def people_stale_contacts(
    min_days: int = 90,
    limit: int = 50,
) -> str:
    """Return person memories with stale or missing last_contact."""
    dl = get_dl()
    result = await dl.people_stale_contacts(min_days=min_days, limit=limit)
    return json.dumps(result, default=str)


@mcp.tool(
    description=(
        "Aggregate mention memories in the last N days, grouped by person, "
        "filtered by minimum mention count. "
        "Params: days (default 30), min_count (default 1). "
        "Returns list of {person_id, mention_count, last_mentioned_at}."
    )
)
@logged_tool
async def people_mentions_window(
    days: int = 30,
    min_count: int = 1,
) -> str:
    """Aggregate mention memories in the last N days, grouped by person_ref."""
    dl = get_dl()
    result = await dl.people_mentions_window(days=days, min_count=min_count)
    return json.dumps(result, default=str)


@mcp.tool(
    description=(
        "List person memories for operator review. Use this before merging duplicate people. "
        "Params: include_merged (default false), collisions_only (default false). "
        "Returns structured JSON with person IDs, names, aliases, reference counts, "
        "relationship counts, and optional first-token collision groups."
    )
)
@logged_tool
async def people_list(
    include_merged: bool = False,
    collisions_only: bool = False,
) -> str:
    """Return person memories and merge-candidate collision groups."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        payload = await list_persons_payload(
            conn,
            include_merged=include_merged,
            collisions_only=collisions_only,
        )
    return json.dumps(payload, default=str)


@mcp.tool(
    description=(
        "Merge one duplicate type=person memory into another. "
        "Recommended workflow: first call people_merge(..., dry_run=true), then call "
        "again with dry_run=false if the source and target direction is correct. "
        "Params: source_id (person to soft-delete), target_id (person to keep), "
        "dry_run (default false), absorb_text (default false). "
        "The write path runs in one DB transaction, repoints mentions/relationships, "
        "updates target aliases, and records metadata.merged_into on the source."
    )
)
@logged_tool
async def people_merge(
    source_id: int,
    target_id: int,
    dry_run: bool = False,
    absorb_text: bool = False,
) -> str:
    """Merge duplicate person memories server-side."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        if dry_run:
            report = await dry_run_people_merge(
                conn,
                source_id,
                target_id,
                absorb_text=absorb_text,
            )
            return json.dumps(
                {
                    "status": "dry_run",
                    "source_id": source_id,
                    "target_id": target_id,
                    "absorb_text": absorb_text,
                    "report": report,
                },
                default=str,
            )

        result = await merge_people_records(
            conn,
            source_id,
            target_id,
            absorb_text=absorb_text,
        )
    return json.dumps(result, default=str)


# ── Shared health-check helpers ───────────────────────────────────────────────

async def _check_db_status() -> dict:
    """Check DB connectivity and return status dict.

    Returns:
        Dict with keys: db_status, db_latency_ms, memory_count, last_ingestion_at.
    """
    db_status = "unreachable"
    db_latency_ms: float | None = None
    memory_count = 0
    last_ingestion_at: str | None = None
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            t0 = time.monotonic()
            await conn.fetchval("SELECT 1")
            db_latency_ms = round((time.monotonic() - t0) * 1000, 2)
            db_status = "ok"
            memory_count = await conn.fetchval("SELECT COUNT(*)::int FROM memories") or 0
            last_row = await conn.fetchrow("SELECT MAX(created_at) AS max FROM memories")
            if last_row and last_row["max"] is not None:
                last_ingestion_at = last_row["max"].isoformat()
    except Exception:
        logger.warning("Health check: DB unreachable", exc_info=True)
    return {
        "db_status": db_status,
        "db_latency_ms": db_latency_ms,
        "memory_count": memory_count,
        "last_ingestion_at": last_ingestion_at,
    }


async def _check_voyage_api_status() -> str:
    """Check Voyage API reachability via a minimal embedding probe.

    Returns:
        One of "ok", "degraded", "unreachable".
    """
    config = get_config()
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                "https://api.voyageai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {config.VOYAGE_API_KEY}"},
                json={"input": ["healthcheck"], "model": config.VOYAGE_MODEL},
            )
        return "ok" if resp.status_code == 200 else "degraded"
    except Exception:
        logger.warning("Health check: Voyage API unreachable", exc_info=True)
        return "unreachable"


@mcp.tool(description="Run diagnostic health check: DB latency, Voyage API status, memory stats, uptime")
@logged_tool
async def doctor() -> str:
    """Return a structured diagnostic report for operational health monitoring.

    Returns:
        JSON string with db_latency_ms, db_status, voyage_api_status,
        memory_count, last_ingestion_at, server_version, uptime_seconds.
    """
    db_info = await _check_db_status()
    voyage_api_status = await _check_voyage_api_status()

    # ── Server metadata ───────────────────────────────────────────────────────
    try:
        server_version = importlib.metadata.version("open-brain")
    except importlib.metadata.PackageNotFoundError:
        server_version = "unknown"

    uptime_seconds = (datetime.now(UTC) - _server_start_time).total_seconds() if _server_start_time else None

    return json.dumps(
        {
            "db_latency_ms": db_info["db_latency_ms"],
            "db_status": db_info["db_status"],
            "voyage_api_status": voyage_api_status,
            "memory_count": db_info["memory_count"],
            "last_ingestion_at": db_info["last_ingestion_at"],
            "server_version": server_version,
            "uptime_seconds": round(uptime_seconds, 3) if uptime_seconds is not None else None,
        }
    )


@mcp.tool(
    description=(
        "Start a durable bounded analysis of session summaries into learning, work, "
        "decision, promotion, duplicate-doctrine, and noise queues. Returns quickly "
        "with a run ID; poll get_session_learning_analysis_run for the result. Writes "
        "only the analysis-run ledger and does not change memories, lifecycle state, "
        "priority, access counts, reviews, or work items. Requires evolution scope. "
        "Params: run_id, limit, project, source, model, cursor"
    )
)
@logged_tool
async def analyze_session_learnings(
    run_id: str | None = None,
    limit: int = 50,
    project: str | None = None,
    source: str | None = None,
    model: str | None = None,
    cursor: str | None = None,
) -> str:
    """Start the shared analyzer behind authenticated MCP transport."""
    _require_scope("evolution")
    run = await _start_session_learning_run(
        run_id=run_id,
        parameters={
            "limit": limit,
            "project": project,
            "source": source,
            "model": model,
            "cursor": cursor,
        },
    )
    return json.dumps(run.to_dict())


@mcp.tool(
    description=(
        "Retrieve a durable session-learning analysis run by ID. Returns running, "
        "completed, or failed state and the terminal report when available. Read-only "
        "and requires evolution scope. Params: run_id"
    )
)
@logged_tool
async def get_session_learning_analysis_run(run_id: str) -> str:
    """Retrieve a durable analyzer result after disconnect or detached execution."""
    _require_scope("evolution")
    run = await _get_session_learning_run(run_id)
    if run is None:
        raise ValueError(f"Session-learning analysis run not found: {run_id}")
    return json.dumps(run.to_dict())


@mcp.tool(
    description=(
        "Record one explicit manual review classification for a session-learning "
        "cluster. Allowed decisions: accept, covered_obsolete, project_only, dismiss. "
        "This appends only to the review ledger; it does not change memories, priority, "
        "lifecycle state, work items, standards, or skills. Requires evolution scope. "
        "Params: review_key, decision, reason, canonical_learning"
    )
)
@logged_tool
async def review_session_learning(
    review_key: str,
    decision: str,
    reason: str,
    canonical_learning: str,
) -> str:
    """Append an authenticated manual cluster review decision."""
    _require_scope("evolution")
    reviewer = _current_user_id.get()
    if not reviewer:
        raise ValueError(
            "An OAuth reviewer identity is required for learning review decisions"
        )
    record = await _record_session_learning_review(
        LearningReviewParams(
            review_key=review_key,
            decision=decision,
            reason=reason,
            canonical_learning=canonical_learning,
            reviewed_by=reviewer,
        )
    )
    return json.dumps(record.to_dict())


@mcp.tool(
    description="Consolidate, deduplicate, and refine memories. "
    "Uses configured LLM for intelligent analysis. Params: scope, limit, dry_run"
)
@logged_tool
async def refine_memories(
    scope: str | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> str:
    """LLM-powered memory refinement."""
    dl = get_dl()
    result = await dl.refine_memories(
        RefineParams(scope=scope, limit=limit, dry_run=dry_run)
    )
    return json.dumps(
        {
            "analyzed": result.analyzed,
            "summary": result.summary,
            "protected_canonical_entities": result.protected_canonical_entities,
            "actions": [vars(a) for a in result.actions],
        }
    )


@mcp.tool(
    description="Classify memories into lifecycle actions: keep | merge | promote | scaffold | archive. "
    "Uses LLM with type-aware logic: learning→promote, session_summary→archive, observation→keep/merge. "
    "dry_run=true previews the full eligible scope without writes, including memories already proposed "
    "under the active policy; dry_run=false stages each not-yet-proposed memory once. "
    "Params: scope (recent|project:<name>|type:<name>|low-priority|session_ref:<prefix>), limit, dry_run"
)
@logged_tool
async def triage_memories(
    scope: str | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> str:
    """LLM-powered memory triage."""
    dl = get_dl()
    result = await dl.triage_memories(
        TriageParams(scope=scope, limit=limit, dry_run=dry_run)
    )
    return json.dumps(
        {
            "analyzed": result.analyzed,
            "summary": result.summary,
            "policy_version": LIFECYCLE_POLICY_VERSION,
            "actions": [vars(a) for a in result.actions],
        }
    )


@mcp.tool(
    description="List persisted lifecycle proposals for human review or recovery. "
    "Defaults to staged actions across policy versions; pass state=null to include all states, "
    "or policy_version to restrict the result. This tool is read-only. "
    "Params: state, policy_version, limit"
)
@logged_tool
async def list_lifecycle_actions(
    state: str | None = "staged",
    policy_version: str | None = None,
    limit: int = 100,
) -> str:
    """Return persisted lifecycle proposals and their review state."""
    dl = get_dl()
    records = await dl.list_lifecycle_actions(
        LifecycleActionQueryParams(
            state=state,
            policy_version=policy_version,
            limit=limit,
        )
    )
    return json.dumps(
        {
            "policy_version": policy_version,
            "state": state,
            "count": len(records),
            "actions": [vars(record) for record in records],
        }
    )


@mcp.tool(
    description="Record the reviewed state of a persisted lifecycle proposal. "
    "Allowed states: staged, resolved, needs_review, failed. Resolved records a reviewed "
    "outcome; it does not prove or execute materialization. This changes only the ledger; "
    "it never materializes, archives, writes files, creates work items, or deletes memories. "
    "Params: action_id, state, note"
)
@logged_tool
async def set_lifecycle_action_state(
    action_id: int,
    state: str,
    note: str | None = None,
) -> str:
    """Persist a human-reviewed lifecycle action state."""
    dl = get_dl()
    record = await dl.set_lifecycle_action_state(
        LifecycleActionStateParams(action_id=action_id, state=state, note=note)
    )
    return json.dumps(vars(record))


@mcp.tool(
    description="Execute materialization for triage actions. "
    "promote→returns a handoff naming the memory ID and writes no file: not "
    "~/.claude/projects/<project>/MEMORY.md and no path from metadata.materialize_path; "
    "a reviewed repository pull request carries the memory, and authority moves only "
    "through the memory-promotion.v1 ledger (promote_memory_authority). "
    "scaffold→creates nothing; the caller creates a hosted issue with `ccore tracker create`. "
    "archive→sets memory priority to 0.1. "
    "merge→delegates to refine_memories. "
    "keep→no-op. "
    "Params: triage_actions (list of {action, memory_id, reason, memory_type, memory_title}), dry_run"
)
@logged_tool
async def materialize_memories(
    triage_actions: list[dict],
    dry_run: bool = False,
) -> str:
    """Materialize triage actions (promote, scaffold, archive, merge, keep)."""
    from open_brain.data_layer.interface import TriageAction

    actions = [
        TriageAction(
            action=a["action"],
            memory_id=a["memory_id"],
            reason=a.get("reason", ""),
            memory_type=a.get("memory_type", "observation"),
            memory_title=a.get("memory_title"),
            executed=False,
        )
        for a in triage_actions
    ]

    dl = get_dl()
    result = await dl.materialize_memories(
        MaterializeParams(triage_actions=actions, dry_run=dry_run)
    )
    return json.dumps(
        {
            "processed": result.processed,
            "summary": result.summary,
            "results": [vars(r) for r in result.results],
        }
    )


@mcp.tool(
    description="Run the safe memory lifecycle pipeline: decay → triage → stage for review. "
    "Never materializes, archives, writes files, or creates work items. Repeated runs stage each memory "
    "at most once for the active policy version. A dry run previews but does not populate the queue. "
    "Returns decay and staging summaries. "
    "Params: scope, dry_run"
)
@logged_tool
async def run_lifecycle_pipeline(
    scope: str | None = None,
    dry_run: bool = False,
) -> str:
    """Decay priorities and stage proposals without materialization side effects."""
    dl = get_dl()

    decay_result = await dl.decay_memories(DecayParams(dry_run=dry_run))
    triage_result = await dl.triage_memories(
        TriageParams(scope=scope, dry_run=dry_run)
    )

    action_counts: dict[str, int] = {}
    for a in triage_result.actions:
        action_counts[a.action] = action_counts.get(a.action, 0) + 1

    proposed_count = len(triage_result.actions)
    newly_staged_count = 0 if dry_run else proposed_count
    return json.dumps(
        {
            "decay_summary": decay_result.summary,
            "decay_protected_canonical_entities": decay_result.protected_canonical_entities,
            "triage_summary": triage_result.summary,
            "analyzed_count": triage_result.analyzed,
            "triage_action_counts": action_counts,
            "policy_version": LIFECYCLE_POLICY_VERSION,
            "proposed_count": proposed_count,
            "newly_staged_count": newly_staged_count,
            "staged_actions": [vars(action) for action in triage_result.actions],
            "materialization_summary": "Disabled: actions staged for review",
            "actions_taken": [],
            "dry_run": dry_run,
        }
    )


@mcp.tool(
    description="Cluster and hard-delete near-duplicate memories using pgvector cosine similarity. "
    "Default threshold=0.87 (empirically calibrated). dry_run=True by default. "
    "Strategies: keep_highest_access (default), keep_latest, keep_most_comprehensive. "
    "Params: scope (project:X, type:Y, or None=all), threshold, strategy, dry_run"
)
@logged_tool
async def compact_memories(
    scope: str | None = None,
    threshold: float = 0.87,
    strategy: str = "keep_highest_access",
    dry_run: bool = True,
) -> str:
    """Cluster near-duplicate memories and optionally hard-delete them."""
    dl = get_dl()
    result = await dl.compact_memories(
        CompactParams(scope=scope, threshold=threshold, strategy=strategy, dry_run=dry_run)
    )
    return json.dumps(
        {
            "clusters_found": result.clusters_found,
            "memories_deleted": result.memories_deleted,
            "memories_kept": result.memories_kept,
            "deleted_ids": result.deleted_ids,
            "protected_canonical_entities": result.protected_canonical_entities,
            "strategy_used": result.strategy_used,
            "plan": [
                {
                    "cluster_id": p.cluster_id,
                    "members": p.members,
                    "canonical_id": p.canonical_id,
                    "to_delete": p.to_delete,
                }
                for p in result.plan
            ],
        }
    )


@mcp.tool(
    description=(
        "Ingest a meeting transcript (text) into open-brain memory. "
        "Extracts attendees, mentioned people, topics, and follow-up tasks via LLM, "
        "then saves meeting + person + interaction memories with relationships. "
        "Returns JSON with meeting_memory_id, person_memory_ids, mention_memory_ids, "
        "interaction_memory_ids, relationship_ids, follow_up_candidates, run_id. "
        "Idempotent: same (source_ref, text) returns the same IDs. "
        "Params: text (str, required), source_ref (str, required — unique ID for this transcript), "
        "medium_hint (str, optional — e.g. 'macwhisper')."
    )
)
@logged_tool
async def ingest_transcript(text: str, source_ref: str, medium_hint: str | None = None) -> str:
    """Ingest a transcript and return IngestResult as JSON."""
    if not text or not text.strip():
        raise ValueError("text must not be empty or whitespace-only")
    from open_brain.ingest.adapters.transcript import TranscriptIngestor
    import dataclasses
    dl = get_dl()
    ingestor = TranscriptIngestor(data_layer=dl)
    result = await ingestor.ingest(text=text, source_ref=source_ref, medium_hint=medium_hint)
    return json.dumps(dataclasses.asdict(result))


@mcp.tool(
    description=(
        "Check whether source references have already been ingested. "
        "Returns one status item per source_ref without recording memory recall usage. "
        "Params: source_refs (list[str], required)."
    )
)
@logged_tool
async def ingest_status(source_refs: list[str]) -> str:
    """Return ingest status for source references."""
    if not isinstance(source_refs, list):
        raise ValueError("source_refs must be a list of strings")
    if len(source_refs) > 500:
        raise ValueError("source_refs must contain at most 500 items")

    normalized_refs: list[str] = []
    seen: set[str] = set()
    for source_ref in source_refs:
        ref = str(source_ref).strip()
        if not ref or ref in seen:
            continue
        seen.add(ref)
        normalized_refs.append(ref)

    dl = get_dl()
    statuses = await dl.ingest_status_by_source_refs(normalized_refs)
    return json.dumps(
        {
            "count": len(normalized_refs),
            "items": [statuses[ref] for ref in normalized_refs],
        },
        default=str,
    )


@mcp.tool(
    description=(
        "Roll back an ingest run by deleting all memories and relationships created with the given run_id. "
        "Returns deletion counts. Non-existent run_id returns zero counts (not an error). "
        "Param: run_id (str, required — the run_id returned by ingest_run())."
    )
)
@logged_tool
async def ingest_rollback(run_id: str) -> str:
    """Delete all memories and relationships for the given ingest run_id."""
    if not run_id or not run_id.strip():
        raise ValueError("run_id must be a non-empty string")
    dl = get_dl()
    result = await dl.delete_by_run_id(run_id)
    return json.dumps({
        "memories_deleted": result.memories,
        "relationships_deleted": result.relationships,
        "run_id": run_id,
    })


@mcp.tool(
    description=(
        "Ingest emails from an IMAP inbox into open-brain memory. "
        "Fetches the most recent `max_messages` emails, stores each as an interaction memory, "
        "and returns a summary of ingested vs skipped (already-ingested) messages. "
        "run_id is auto-injected via the ingest_run context manager so all memories "
        "from this call share the same run_id (use ingest_rollback to undo). "
        "Credentials are resolved via 1Password CLI using config_ref as the op:// reference. "
        "Params: config_ref (str, required — 1Password op:// reference for IMAP password), "
        "max_messages (int, optional, default 50)."
    )
)
@logged_tool
async def ingest_email_inbox(config_ref: str, max_messages: int = 50) -> str:
    """Ingest IMAP inbox emails and return a summary as JSON.

    Returns JSON with keys: ingested (int), skipped (int), run_id (str | None).
    """
    if not config_ref or not config_ref.strip():
        raise ValueError("config_ref must be a non-empty 1Password op:// reference")

    if max_messages < 0:
        raise ValueError("max_messages must be >= 0")

    if max_messages == 0:
        return json.dumps({"ingested": 0, "skipped": 0, "run_id": None})

    from open_brain.ingest.adapters.email_imap import IMAPEmailIngestor
    from open_brain.ingest.runs import ingest_run

    dl = get_dl()
    ingestor = IMAPEmailIngestor.from_config(
        data_layer=dl,
        password_op_ref_override=config_ref,
    )

    with ingest_run() as run_id:
        ingested, skipped = await ingestor.ingest_inbox(max_messages=max_messages)

    return json.dumps({"ingested": ingested, "skipped": skipped, "run_id": run_id})


# ─── FastAPI App ──────────────────────────────────────────────────────────────

# Build the MCP sub-app first so session_manager is available
_mcp_app = mcp.streamable_http_app(transport_security=_transport_security)

# OAuth paths that must remain unauthenticated
_PUBLIC_PATHS = {
    "/authorize", "/authorize/submit", "/token", "/register", "/revoke",
    "/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource", "/health",
}


class BearerAuthMiddleware(BaseHTTPMiddleware):
    """Validate Bearer tokens on MCP endpoints (everything not in _PUBLIC_PATHS)."""

    def _get_api_keys(self) -> frozenset[str]:
        """Return valid API keys from current config (config is cached by get_config())."""
        config = get_config()
        return frozenset(k.strip() for k in config.API_KEYS.split(",") if k.strip())

    async def dispatch(self, request: Request, call_next):
        if request.url.path in _PUBLIC_PATHS:
            return await call_next(request)

        # Check API key first (for hooks and CLI clients)
        api_key = request.headers.get("x-api-key", "")
        if api_key:
            if api_key in self._get_api_keys():
                # API keys grant memory + evolution scopes for MCP tool access.
                # Admin scope is intentionally excluded — admin is reserved for
                # OAuth sessions. Token management endpoints accept _is_api_key_auth
                # as an alternative to admin scope.
                # Stable logical actor for the configured API-key path.
                # Never derive from raw credential material (including digests).
                scopes_token = _current_scopes.set(("memory", "evolution"))
                api_key_token = _is_api_key_auth.set(True)
                user_token = _current_user_id.set("api-key:configured")
                try:
                    return await call_next(request)
                finally:
                    _current_scopes.reset(scopes_token)
                    _is_api_key_auth.reset(api_key_token)
                    _current_user_id.reset(user_token)
            return JSONResponse(
                {"error": "unauthorized", "error_description": "Invalid API key"},
                status_code=401,
            )

        # Check URL token (?token= query param) — third auth path
        url_token_raw = request.query_params.get("token", "")
        if url_token_raw:
            # Redact token value in query_string BEFORE calling call_next (for access logs)
            raw_qs = request.scope.get("query_string", b"")
            request.scope["query_string"] = re.sub(
                rb"(token=)[^&]+", rb"\1REDACTED", raw_qs
            )

            token_hash = hashlib.sha256(url_token_raw.encode()).hexdigest()
            try:
                pool = await get_pool()
                row = await pool.fetchrow(
                    """
                    SELECT name, scopes, expires_at
                    FROM url_tokens
                    WHERE token_hash = $1
                      AND revoked_at IS NULL
                      AND expires_at > NOW()
                    """,
                    token_hash,
                )
            except Exception:
                logger.exception("URL token DB lookup failed")
                return JSONResponse(
                    {"error": "service_unavailable", "error_description": "Token verification temporarily unavailable"},
                    status_code=503,
                )

            if row is None:
                return JSONResponse(
                    {"error": "unauthorized", "error_description": "Invalid, expired, or revoked URL token"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )

            # Parse scopes from DB row; strip admin scope (never grantable)
            raw_scopes = row["scopes"]
            if isinstance(raw_scopes, str):
                scopes_list = json.loads(raw_scopes)
            else:
                scopes_list = list(raw_scopes)
            safe_scopes = tuple(s for s in scopes_list if s != "admin")

            # Stable actor from the URL-token record name (never the raw secret).
            token_name = str(row["name"])
            scopes_token = _current_scopes.set(safe_scopes)
            user_token = _current_user_id.set(f"url-token:{token_name}")
            try:
                return await call_next(request)
            finally:
                _current_scopes.reset(scopes_token)
                _current_user_id.reset(user_token)

        # Fall back to Bearer token
        auth_header = request.headers.get("authorization", "")
        if not auth_header.startswith("Bearer "):
            return JSONResponse(
                {"error": "unauthorized", "error_description": "Missing Bearer token or API key"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        token = auth_header[7:]  # Strip "Bearer "
        try:
            # verify_token validates signature + expiry; verify_access_token checks revocation
            verified = verify_token(token)
            provider = get_provider()
            provider.verify_access_token(token)
            user_token = _current_user_id.set(verified.sub)
            scopes_token = _current_scopes.set(tuple(verified.scopes))
        except Exception:
            return JSONResponse(
                {"error": "unauthorized", "error_description": "Invalid or expired token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        try:
            return await call_next(request)
        finally:
            _current_user_id.reset(user_token)
            _current_scopes.reset(scopes_token)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage MCP session manager and DB pool lifecycle.

    Server-side files expected at their configured paths (NOT in git):
    - config.CLIENTS_FILE (default: /opt/open-brain/clients.json) — OAuth client registrations
    - config.USERS_FILE   (default: /opt/open-brain/users.json)   — multi-user credentials
      Format: [{"username": "alice", "password": "secret"}, ...]
      If absent, falls back to single-user AUTH_USER/AUTH_PASSWORD env vars.
    """
    global _server_start_time
    config = get_config()
    _server_start_time = datetime.now(UTC)
    logger.info("open-brain starting on port %d", config.PORT)
    async with mcp.session_manager.run():
        yield
    await close_pool()


app = FastAPI(title="open-brain MCP Server", version="0.29.0", lifespan=lifespan)
app.add_middleware(BearerAuthMiddleware)


@app.exception_handler(ScopeDeniedError)
async def scope_denied_handler(request: Request, exc: ScopeDeniedError) -> JSONResponse:
    """Return 403 Forbidden when a caller lacks the required OAuth scope."""
    return JSONResponse(
        {"error": "forbidden", "error_description": str(exc)},
        status_code=403,
    )


# ─── OAuth 2.1 Routes ─────────────────────────────────────────────────────────

@app.get("/authorize")
async def authorize(
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    code_challenge_method: str = "",
    response_type: str = "code",
    state: str = "",
    scope: str = "",
) -> HTMLResponse:
    """Render the OAuth login form."""
    provider = get_provider()
    _validate_authorization_request(
        client_id=client_id,
        redirect_uri=redirect_uri,
        response_type=response_type,
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
    )
    # Load client name from clients file if available
    client_name = _load_client_name(client_id)
    html = provider.build_login_form(
        client_name=client_name,
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
        state=state,
        scopes=scope.split() if scope else [],
    )
    return HTMLResponse(content=html)


@app.post("/authorize/submit")
async def authorize_submit(
    username: str = Form(...),
    password: str = Form(...),
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    code_challenge: str = Form(...),
    code_challenge_method: str = Form(...),
    state: str = Form(default=""),
    scopes: str = Form(default=""),
) -> RedirectResponse:
    """Handle login form submission."""
    provider = get_provider()
    _validate_authorization_request(
        client_id=client_id,
        redirect_uri=redirect_uri,
        response_type="code",
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
    )
    _success, redirect_url = provider.handle_login_submit(
        username=username,
        password=password,
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
        state=state,
        scopes_str=scopes,
    )
    return RedirectResponse(url=redirect_url, status_code=302)


@app.post("/token")
async def token_endpoint(request: Request) -> JSONResponse:
    """OAuth token endpoint: code exchange and refresh."""
    body = await request.form()
    grant_type = body.get("grant_type")
    provider = get_provider()

    if grant_type == "authorization_code":
        code = body.get("code", "")
        client_id = body.get("client_id", "")
        code_verifier = body.get("code_verifier", "")
        redirect_uri = body.get("redirect_uri", "")
        try:
            tokens = provider.exchange_authorization_code(
                str(client_id),
                str(code),
                str(code_verifier),
                str(redirect_uri),
            )
            return JSONResponse({
                "access_token": tokens.access_token,
                "token_type": tokens.token_type,
                "expires_in": tokens.expires_in,
                "refresh_token": tokens.refresh_token,
            })
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    elif grant_type == "refresh_token":
        refresh_token = body.get("refresh_token", "")
        client_id = body.get("client_id", "")
        try:
            tokens = provider.exchange_refresh_token(str(client_id), str(refresh_token))
            return JSONResponse({
                "access_token": tokens.access_token,
                "token_type": tokens.token_type,
                "expires_in": tokens.expires_in,
                "refresh_token": tokens.refresh_token,
            })
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    raise HTTPException(status_code=400, detail="Unsupported grant_type")


@app.post("/revoke")
async def revoke_endpoint(request: Request) -> JSONResponse:
    """OAuth token revocation endpoint."""
    body = await request.form()
    token = body.get("token", "")
    provider = get_provider()
    provider.revoke_token(str(token))
    return JSONResponse({})


@app.post("/register")
async def register_client(request: Request) -> JSONResponse:
    """Dynamic Client Registration (RFC 7591)."""
    body = await request.json()
    provider = get_provider()
    client = provider.register_client(
        client_name=body.get("client_name", "MCP Client"),
        redirect_uris=body.get("redirect_uris", []),
        grant_types=body.get("grant_types", ["authorization_code", "refresh_token"]),
        response_types=body.get("response_types", ["code"]),
        scope=body.get("scope", ""),
    )
    return JSONResponse(
        {
            "client_id": client.client_id,
            "client_name": client.client_name,
            "redirect_uris": client.redirect_uris,
            "grant_types": client.grant_types,
            "response_types": client.response_types,
            "scope": client.scope,
            "client_id_issued_at": client.client_id_issued_at,
        },
        status_code=201,
    )


# ─── URL Token Endpoints ──────────────────────────────────────────────────────

@app.post("/token/url")
async def issue_url_token(request: Request) -> JSONResponse:
    """Issue a URL-based opaque token (requires admin scope).

    Body: {"name": str, "scopes": [str], "expires_in_days": int}
    Returns: {"token": str, "name": str, "scopes": [str], "expires_at": str}

    The raw token is returned exactly once — it is never stored.
    Requesting admin scope returns 422 — admin is never grantable to URL tokens.
    """
    if not _is_api_key_auth.get():
        _require_scope("admin")

    body = await request.json()
    name = str(body.get("name", "")).strip()
    if not name:
        return JSONResponse(
            {"error": "invalid_request", "error_description": "name is required"},
            status_code=400,
        )

    requested_scopes: list[str] = [s for s in body.get("scopes", []) if isinstance(s, str)]
    # Reject if admin scope is explicitly requested — never grantable to URL tokens (AK6)
    if "admin" in requested_scopes:
        return JSONResponse(
            {"error": "invalid_scope", "error_description": "admin scope cannot be granted to URL tokens"},
            status_code=422,
        )
    # no-op after 422 guard above; retained as belt-and-suspenders
    safe_scopes = [s for s in requested_scopes if s != "admin"]

    # Validate scope names against known valid scopes
    for scope in safe_scopes:
        if scope not in _VALID_URL_TOKEN_SCOPES:
            return JSONResponse(
                {"error": "invalid_request", "error_description": f"Unknown scope: {scope}"},
                status_code=422,
            )

    try:
        expires_in_days = int(body.get("expires_in_days", 365))
    except (ValueError, TypeError):
        return JSONResponse(
            {"error": "invalid_request", "error_description": "expires_in_days must be a positive integer"},
            status_code=400,
        )
    if expires_in_days <= 0:
        return JSONResponse(
            {"error": "invalid_request", "error_description": "expires_in_days must be positive"},
            status_code=400,
        )
    if expires_in_days > 3650:
        return JSONResponse(
            {"error": "invalid_request", "error_description": "expires_in_days cannot exceed 3650 (10 years)"},
            status_code=400,
        )

    raw_token = secrets.token_hex(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    expires_at = datetime.now(UTC) + timedelta(days=expires_in_days)

    pool = await get_pool()
    try:
        await pool.execute(
            """
            INSERT INTO url_tokens (name, token_hash, scopes, expires_at)
            VALUES ($1, $2, $3::jsonb, $4)
            """,
            name,
            token_hash,
            json.dumps(safe_scopes),
            expires_at,
        )
    except asyncpg.exceptions.UniqueViolationError:
        return JSONResponse(
            {"error": "conflict", "error_description": "A URL token with this name already exists"},
            status_code=409,
        )

    return JSONResponse(
        {
            "token": raw_token,
            "name": name,
            "scopes": safe_scopes,
            "expires_at": expires_at.isoformat(),
        },
        status_code=201,
    )


@app.delete("/token/url/{name}")
async def revoke_url_token(name: str) -> JSONResponse:
    """Revoke a URL token by name (requires admin scope).

    Sets revoked_at to NOW() for the named token.
    Returns 200 even if the token doesn't exist (idempotent).
    """
    if not _is_api_key_auth.get():
        _require_scope("admin")

    pool = await get_pool()
    await pool.execute(
        """
        UPDATE url_tokens
        SET revoked_at = NOW()
        WHERE name = $1 AND revoked_at IS NULL
        """,
        name,
    )

    return JSONResponse({"revoked": name})


@app.get("/.well-known/oauth-authorization-server")
async def oauth_metadata() -> JSONResponse:
    """OAuth 2.1 server metadata."""
    config = get_config()
    base = config.MCP_SERVER_URL.rstrip("/")
    return JSONResponse({
        "issuer": base,
        "authorization_endpoint": f"{base}/authorize",
        "token_endpoint": f"{base}/token",
        "registration_endpoint": f"{base}/register",
        "revocation_endpoint": f"{base}/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
    })


def _load_client_name(client_id: str) -> str:
    """Load client name from dynamic registry or clients JSON file."""
    # Check dynamically registered clients first
    provider = get_provider()
    registered = provider.get_client(client_id)
    if registered:
        return registered.client_name
    # Fall back to static clients file
    try:
        config = get_config()
        clients_path = Path(config.CLIENTS_FILE)
        if clients_path.exists():
            clients = json.loads(clients_path.read_text())
            for client in clients:
                if client.get("client_id") == client_id:
                    return client.get("client_name", "MCP Client")
    except Exception:
        pass
    return "MCP Client"


def _load_static_client(client_id: str) -> dict[str, Any] | None:
    """Return one statically registered OAuth client, if configured."""
    try:
        clients_path = Path(get_config().CLIENTS_FILE)
        if not clients_path.exists():
            return None
        clients = json.loads(clients_path.read_text(encoding="utf-8"))
        if not isinstance(clients, list):
            return None
        return next(
            (
                client
                for client in clients
                if isinstance(client, dict) and client.get("client_id") == client_id
            ),
            None,
        )
    except (OSError, json.JSONDecodeError):
        return None


def _validate_authorization_request(
    *,
    client_id: str,
    redirect_uri: str,
    response_type: str,
    code_challenge: str,
    code_challenge_method: str,
) -> None:
    """Validate OAuth authorization parameters before rendering or login."""
    if response_type != "code":
        raise HTTPException(status_code=400, detail="Unsupported response_type")
    if code_challenge_method != "S256":
        raise HTTPException(status_code=400, detail="code_challenge_method must be S256")
    if len(code_challenge) != 43 or any(
        character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        for character in code_challenge
    ):
        raise HTTPException(status_code=400, detail="Invalid S256 code_challenge")

    registered = get_provider().get_client(client_id)
    if registered is not None:
        redirect_uris = registered.redirect_uris
    else:
        static_client = _load_static_client(client_id)
        redirect_uris = static_client.get("redirect_uris", []) if static_client else []
    if redirect_uri not in redirect_uris:
        raise HTTPException(status_code=400, detail="Unregistered redirect_uri")


@app.get("/.well-known/oauth-protected-resource")
async def oauth_protected_resource() -> JSONResponse:
    """OAuth 2.0 Protected Resource Metadata (RFC 9728)."""
    config = get_config()
    base = config.MCP_SERVER_URL.rstrip("/")
    return JSONResponse({
        "resource": base,
        "authorization_servers": [base],
        "bearer_methods_supported": ["header"],
    })


@app.get("/health")
async def health() -> JSONResponse:
    """Health check endpoint with subsystem status.

    Returns HTTP 200 if DB is reachable, HTTP 503 if DB is down.
    Voyage API is checked only via doctor() on demand, not here.
    """
    db_info = await _check_db_status()
    db_status = db_info["db_status"]
    memory_count = db_info["memory_count"]

    status = "ok" if db_status == "ok" else "unhealthy"
    http_status = 200 if db_status == "ok" else 503
    return JSONResponse(
        {
            "status": status,
            "service": "open-brain",
            "runtime": "python",
            "db": db_status,
            "memory_count": memory_count,
        },
        status_code=http_status,
    )


# ─── REST API Endpoints (Hook + CLI Clients) ──────────────────────────────────
#
# Endpoints (all require X-API-Key or Bearer token auth unless noted):
#   POST /api/ingest                    — ingest single tool observation (PostToolUse hook)
#   POST /api/session-end               — generate session summary from transcript turns (SessionEnd hook)
#   POST /api/session-capture           — extract observations from conversation transcript
#   POST /api/worktree-session-summary  — generate summary from worktree session turn batch
#   DELETE /api/memories                — delete memories by IDs or filter
#   GET /api/context                    — get recent memory context (markdown or JSON)

# Skip list for observation capture — tools with no learning value
_INGEST_SKIP_TOOLS = {
    "Read", "Glob", "Grep", "Skill", "ToolSearch", "AskUserQuestion",
    "TaskCreate", "TaskUpdate", "TaskGet", "TaskList", "TaskOutput", "TaskStop",
    "CronCreate", "CronDelete", "CronList", "SendMessage",
    "ListMcpResourcesTool", "ReadMcpResourceTool",
    "EnterPlanMode", "ExitPlanMode", "EnterWorktree",
    "NotebookEdit",
}


@app.post("/api/ingest")
async def api_ingest(request: Request) -> JSONResponse:
    """Ingest tool observation from a Claude Code hook. Returns 202, processes async."""
    body = await request.json()
    tool_name = body.get("tool_name", "")

    # Server-side skip list check
    if tool_name in _INGEST_SKIP_TOOLS:
        return JSONResponse({"status": "skipped"}, status_code=202)

    asyncio.create_task(_process_ingest(body))

    return JSONResponse({"status": "accepted"}, status_code=202)


async def _process_ingest(body: dict) -> None:
    """Background task: extract observation from tool data and save."""
    try:
        tool_name = body.get("tool_name", "")
        tool_input = body.get("tool_input", "")
        tool_response = body.get("tool_response", "")
        project = body.get("project", "unknown")
        session_id = body.get("session_id", "")
        cwd = body.get("cwd", "")

        extraction = await _extract_observation(tool_name, tool_input, tool_response, cwd)
        if not extraction:
            return

        dl = get_dl()
        if session_id:
            source_ref = f"agent-session:claude:{session_id}"
        else:
            event_fingerprint = hashlib.sha256(
                json.dumps(body, sort_keys=True, default=str).encode()
            ).hexdigest()
            source_ref = f"hook-event:{event_fingerprint}"
        await dl.save_memory(
            SaveMemoryParams(
                text=extraction["content"],
                type=extraction.get("type", "observation"),
                project=project,
                title=extraction.get("title"),
                subtitle=extraction.get("subtitle"),
                narrative=extraction.get("narrative"),
                session_ref=session_id if session_id else None,
                provenance={
                    "producer": "post-tool-use",
                    "source_ref": source_ref,
                },
            )
        )
        logger.info("Ingested observation: %s [%s]", extraction.get("title", ""), tool_name)
    except Exception:
        logger.exception("Failed to process ingest")


async def _extract_observation(
    tool_name: str, tool_input: str, tool_response: str, cwd: str
) -> dict | None:
    """Use LLM to extract a structured observation from tool data."""
    prompt = f"""Extract a concise, meaningful observation from this tool execution.

Tool: {tool_name}
Working Directory: {cwd}
Input: {tool_input[:2000]}
Output: {tool_response[:2000]}

Respond in JSON with these fields:
- "title": short headline (max 80 chars) capturing the core action
- "type": one of: bugfix, feature, refactor, discovery, decision, change
- "content": 2-4 sentences describing WHAT happened and WHY it matters. This is the primary searchable text.
- "subtitle": one-line secondary label or tags (max 100 chars)
- "narrative": optional broader context or reasoning (1-2 sentences, or null if not needed)
- "skip": true if this tool execution has no learning value (routine operations, failed reads, etc.)

Rules:
- Focus on the LEARNING or CHANGE, not the mechanics of the tool
- If the tool execution is routine (e.g., running tests with no failures, simple file reads), set skip=true
- Content should be self-contained and understandable without seeing the raw tool data
- Use the working directory to infer project context

Respond with ONLY valid JSON, no markdown fences."""

    try:
        response = await llm_complete(
            [LlmMessage(role="user", content=prompt)],
            max_tokens=512,
        )
        result = parse_llm_json(response)

        if result.get("skip"):
            return None

        return result
    except Exception:
        logger.exception("Extraction failed")
        return None


@app.post("/api/session-end")
async def api_session_end(request: Request) -> JSONResponse:
    """Generate session summary from transcript turns (SessionEnd hook safety-net).

    Body schema:
        session_id (str): session identifier
        project (str, optional): project name; auto-detected from cwd if missing
        turns (list, required): list of raw transcript turn dicts
        reason (str, optional): SessionEnd reason (e.g. 'stop', 'clear')
        cwd (str, optional): working directory for project auto-detection
        transcript_path (str, optional): source transcript path (informational)
        model_id (str, optional): model that ran the session
        harness (str, optional): harness that ran the session (e.g. 'claude-code')

    model_id/harness land in metadata.execution_context, never in provenance.
    Returns 202 immediately (fire-and-forget); empty or non-list turns → 202 no-op.
    Auth: X-API-Key header (handled by BearerAuthMiddleware).
    """
    body = await request.json()

    turns = body.get("turns")
    if not isinstance(turns, list) or not turns:
        return JSONResponse({"status": "accepted"}, status_code=202)

    asyncio.create_task(_process_session_end(body))
    return JSONResponse({"status": "accepted"}, status_code=202)


async def _process_session_end(body: dict) -> None:
    """Background task: summarize transcript turns and save session summary."""
    try:
        from open_brain.execution_context import build_execution_context
        from open_brain.session_summary import summarize_transcript_turns

        session_id = body.get("session_id", "")
        project = body.get("project") or "unknown"
        turns = body.get("turns", [])
        reason = body.get("reason")

        if not session_id:
            logger.warning("session-end: called without session_id, skipping")
            return

        await summarize_transcript_turns(
            project=project,
            session_id=session_id,
            turns=turns,
            source="session-end-hook",
            reason=reason,
            execution_context=build_execution_context(
                body.get("model_id"), body.get("harness")
            ),
        )
    except Exception:
        logger.exception("Failed to process session-end")


@app.post("/api/worktree-session-summary")
async def api_worktree_session_summary(request: Request) -> JSONResponse:
    """Ingest a batch of worktree session turns and generate a session summary.

    Body schema:
        worktree (str): path to the worktree (e.g. '.claude/worktrees/feature-x7s')
        project (str, required): project name
        turns (list, required, non-empty): list of turn dicts with ts, agent, session_id,
            user_input_excerpt, assistant_summary_excerpt, tool_calls fields

    Returns 202 Accepted immediately; summary is generated and stored asynchronously.
    Returns 400 if project is missing or turns is empty.
    Auth: X-API-Key header (handled by BearerAuthMiddleware).
    """
    body = await request.json()

    if not body.get("project"):
        return JSONResponse({"error": "project is required"}, status_code=400)

    turns = body.get("turns")
    if not isinstance(turns, list) or not turns:
        return JSONResponse({"error": "turns must be a non-empty array"}, status_code=400)

    asyncio.create_task(_process_worktree_session_summary(body))

    return JSONResponse({"status": "accepted"}, status_code=202)


async def _process_worktree_session_summary(body: dict) -> None:
    """Background task: build Haiku summary from worktree session turns and save to memory."""
    try:
        project = body.get("project", "unknown")
        worktree = body.get("worktree", "")
        turns = body.get("turns", [])

        # Filter to valid dicts only — skip any malformed entries
        valid_turns = [t for t in turns if isinstance(t, dict)]
        if not valid_turns:
            logger.warning("worktree_session_summary: no valid turn dicts in payload, skipping")
            return

        # Build prompt from valid_turns
        turn_lines = []
        for t in valid_turns:
            ts = t.get("ts", "")
            agent = t.get("agent", "")
            hook = t.get("hook_type", "")
            user_exc = t.get("user_input_excerpt", "")
            asst_exc = t.get("assistant_summary_excerpt", "")
            tool_calls = t.get("tool_calls", [])
            if isinstance(tool_calls, list):
                tools_str = ", ".join(
                    f"{tc.get('name', '')}({tc.get('target', '')})"
                    for tc in tool_calls
                    if isinstance(tc, dict)
                )
            else:
                tools_str = ""
            turn_lines.append(
                f"[{ts}] {agent} ({hook})\n"
                f"  User: {user_exc}\n"
                f"  Assistant: {asst_exc}\n"
                f"  Tools: {tools_str}"
            )

        turns_text = "\n\n".join(turn_lines)

        # Truncate to prevent context overflow for long-lived worktrees.
        # Keep head + tail so the model sees both setup context and the session outcome,
        # matching the /api/session-capture truncation idiom.
        if len(turns_text) > _MAX_TURNS_TEXT:
            half = _MAX_TURNS_TEXT // 2
            turns_text = turns_text[:half] + "\n\n[...truncated...]\n\n" + turns_text[-half:]

        summary_prompt = f"""Summarize this worktree coding session based on the turn log below.

Project: {project}
Worktree: {worktree}

Turn log:
{turns_text}

Respond in JSON:
- "title": short session headline (max 80 chars)
- "content": 3-5 sentence summary covering what was worked on, key actions, and outcome
- "narrative": what was learned or discovered (1-2 sentences, or null)

Respond with ONLY valid JSON, no markdown fences."""

        response = await llm_complete(
            [LlmMessage(role="user", content=summary_prompt)],
            max_tokens=512,
        )
        summary = parse_llm_json(response)

        # Build session_ref from sorted unique session_ids
        session_ids = sorted({t["session_id"] for t in valid_turns if t.get("session_id")})
        session_ref = ",".join(session_ids)

        # Metadata fields
        last_ts = valid_turns[-1].get("ts")
        agent = valid_turns[-1].get("agent", "")
        metadata: dict = {
            "source": "worktree-session-summary",
            "worktree": worktree,
            "agent": agent,
            "turn_count": len(valid_turns),
            "last_ts": last_ts,
        }

        dl = get_dl()
        if session_ref:
            session_source_ref = (
                f"agent-session:{agent.lower() or 'worktree'}:{session_ref}"
            )
        else:
            session_source_ref = (
                f"worktree-session:{project}:{worktree}:{last_ts or 'unknown'}"
            )
        await dl.save_memory(
            SaveMemoryParams(
                text=summary.get("content", f"Worktree session summary for {worktree}."),
                type="session_summary",
                project=project,
                title=summary.get("title", f"Worktree session: {worktree}"),
                narrative=summary.get("narrative"),
                session_ref=session_ref if session_ref else None,
                metadata=metadata,
                provenance={
                    "producer": "worktree-session-summary",
                    "source_ref": session_source_ref,
                },
            )
        )
        logger.info(
            "Worktree session summary saved for %s [%s turns]", worktree, len(valid_turns)
        )
    except Exception:
        logger.exception("Failed to process worktree session summary")


@app.post("/api/session-capture")
async def api_session_capture(request: Request) -> JSONResponse:
    """Extract observations from a conversation transcript and save them.

    Body: {
        "session_id": "abc123",
        "project": "open-brain",
        "conversation": "User: ... \nAssistant: ...",
        "message_count": 15
    }

    Skips sessions with fewer than 3 user messages (rate limiting).
    Returns 202, processes async.
    """
    body = await request.json()
    message_count = body.get("message_count", 0)

    if message_count < 3:
        return JSONResponse({"status": "skipped", "reason": "too_few_messages"}, status_code=202)

    asyncio.create_task(_process_session_capture(body))
    return JSONResponse({"status": "accepted"}, status_code=202)


async def _process_session_capture(body: dict) -> None:
    """Background task: extract observations from conversation and save."""
    try:
        session_id = body.get("session_id", "")
        project = body.get("project", "unknown")
        conversation = body.get("conversation", "")

        if not conversation.strip():
            logger.warning("Session capture called with empty conversation")
            return

        # Truncate to ~8k chars to stay within Haiku context
        if len(conversation) > 8000:
            conversation = conversation[:4000] + "\n\n[...truncated...]\n\n" + conversation[-4000:]

        extraction_prompt = f"""Analyze this coding conversation and extract the most important observations.

Project: {project}
Session ID: {session_id}

Conversation:
{conversation}

Extract 1-5 observations (only things worth remembering for future sessions).
Focus on: decisions made, problems solved, new knowledge gained, patterns discovered.
Skip: routine operations, greetings, simple file reads, test runs with no issues.

Respond with ONLY valid JSON (no markdown fences):
{{
  "observations": [
    {{
      "title": "short headline (max 80 chars)",
      "type": "decision|discovery|bugfix|feature|refactor|change|learning",
      "content": "2-4 sentences describing WHAT and WHY",
      "narrative": "optional broader context (1-2 sentences, or null)"
    }}
  ],
  "session_summary": {{
    "title": "short session headline (max 80 chars)",
    "content": "3-5 sentence summary of the session",
    "narrative": "what was learned or discovered (1-2 sentences, or null)"
  }}
}}

If nothing worth remembering happened, return: {{"observations": [], "session_summary": null}}"""

        # Session-capture is the heaviest LLM workload (8k input, 1k output).
        # Use LLM_MODEL_CAPTURE if set, otherwise fall back to LLM_MODEL.
        config = get_config()
        capture_model = config.LLM_MODEL_CAPTURE or config.LLM_MODEL

        response = await llm_complete(
            [LlmMessage(role="user", content=extraction_prompt)],
            model=capture_model,
            max_tokens=1024,
        )
        result = parse_llm_json(response)

        dl = get_dl()
        source_ref = f"agent-session:claude:{session_id}"

        # Save individual observations
        for obs in result.get("observations", []):
            await dl.save_memory(
                SaveMemoryParams(
                    text=obs["content"],
                    type=obs.get("type", "discovery"),
                    project=project,
                    title=obs.get("title"),
                    narrative=obs.get("narrative"),
                    session_ref=session_id,
                    provenance={
                        "producer": "session-capture",
                        "source_ref": source_ref,
                    },
                )
            )

        # Save session summary
        summary = result.get("session_summary")
        if summary and summary.get("content"):
            await dl.save_memory(
                SaveMemoryParams(
                    text=summary["content"],
                    type="session_summary",
                    project=project,
                    title=summary.get("title", "Session summary"),
                    narrative=summary.get("narrative"),
                    session_ref=session_id,
                    provenance={
                        "producer": "session-capture",
                        "source_ref": source_ref,
                    },
                )
            )

        obs_count = len(result.get("observations", []))
        logger.info(
            "Session capture: %d observations + summary for %s [%s]",
            obs_count, session_id, project,
        )
    except Exception:
        logger.exception("Failed to process session capture")


@mcp.tool(
    description="Generate a routine daily memory review for one date. "
    "Base memory-scope tool like search/timeline, not an evolution-gated briefing. "
    "Returns date-bounded entries, source references, unresolved inbox captures, and counts. "
    "Params: date (YYYY-MM-DD, required), project (optional filter)"
)
@logged_tool
async def daily_review(
    date: str,
    project: str | None = None,
) -> str:
    """Generate a routine daily review using base memory-scope reads."""
    try:
        dl = get_dl()
        result = await generate_daily_review(dl, date=date, project=project)
        return json.dumps(asdict(result), default=str)
    except Exception:
        logger.exception("daily_review failed")
        raise


@mcp.tool(
    description="Generate weekly briefing: memory counts, top entities, theme trends (emerging/declining), "
    "open loops (unresolved action items), cross-project connections, and decay warnings (stale memories). "
    "Params: weeks_back (default 1), project (optional filter)"
)
@logged_tool
async def weekly_briefing(
    weeks_back: int = 1,
    project: str | None = None,
) -> str:
    """Generate a structured weekly briefing with cross-type time-bridged insights."""
    _require_scope("evolution")
    try:
        dl = get_dl()
        result = await generate_weekly_briefing(dl, weeks_back=weeks_back, project=project)
        return json.dumps(asdict(result), default=str)
    except Exception:
        logger.exception("weekly_briefing failed")
        raise


@mcp.tool(description="Analyze briefing engagement: response rates by type over last N days. Returns EngagementReport.")
@logged_tool
async def analyze_briefing_engagement(
    days_back: int = 7,
    project: str | None = None,
) -> str:
    """Analyze briefing engagement: response rates by type over last N days."""
    _require_scope("evolution")
    dl = get_dl()
    try:
        report = await analyze_engagement(dl, days_back=days_back, project=project)
        return json.dumps({
            "period_days": report.period_days,
            "total_briefings": report.total_briefings,
            "has_sufficient_data": report.has_sufficient_data,
            "by_type": [
                {
                    "briefing_type": e.briefing_type,
                    "total_count": e.total_count,
                    "responded_count": e.responded_count,
                    "response_rate": e.response_rate,
                }
                for e in report.by_type
            ],
        })
    except Exception:
        logger.exception("analyze_briefing_engagement failed")
        raise


@mcp.tool(description="Generate ONE self-improvement suggestion based on engagement (rate-limited to 1 per 7 days). Returns suggestion or null.")
@logged_tool
async def generate_evolution_suggestion(
    days_back: int = 7,
    project: str | None = None,
) -> str:
    """Generate one self-improvement suggestion based on briefing engagement."""
    _require_scope("evolution")
    dl = get_dl()
    try:
        report = await analyze_engagement(dl, days_back=days_back, project=project)
        suggestion = await generate_suggestion(report, dl, project=project)
        if suggestion is None:
            return json.dumps({"suggestion": None})
        return json.dumps({
            "suggestion": {
                "id": suggestion.id,
                "action": suggestion.action,
                "briefing_type": suggestion.briefing_type,
                "reason": suggestion.reason,
                "response_rate": suggestion.response_rate,
            }
        })
    except Exception:
        logger.exception("generate_evolution_suggestion failed")
        raise


@mcp.tool(description="Log approval/rejection of an evolution suggestion. Approved changes saved as type=evolution. briefing_type, if provided, enables 30-day rejection suppression so the same briefing type is not re-proposed within 30 days.")
@logged_tool
async def log_evolution_approval(
    suggestion_id: int,
    approved: bool,
    project: str | None = None,
    briefing_type: str | None = None,
) -> str:
    """Log approval or rejection of an evolution suggestion."""
    _require_scope("evolution")
    dl = get_dl()
    try:
        await _log_evolution_approval(dl, suggestion_id=suggestion_id, approved=approved, project=project, briefing_type=briefing_type)
        action_label = "approved" if approved else "rejected"
        return json.dumps({"status": "logged", "suggestion_id": suggestion_id, "action": action_label})
    except Exception:
        logger.exception("log_evolution_approval failed")
        raise


@mcp.tool(description="Query evolution history: past suggestions and approvals.")
@logged_tool
async def query_evolution_history_tool(
    limit: int = 20,
    project: str | None = None,
) -> str:
    """Query evolution history: past suggestions and approvals."""
    _require_scope("evolution")
    dl = get_dl()
    try:
        memories = await query_evolution_history(dl, limit=limit, project=project)
        return json.dumps({
            "count": len(memories),
            "history": [
                {
                    "id": m.id,
                    "title": m.title,
                    "metadata": m.metadata,
                    "created_at": m.created_at,
                }
                for m in memories
            ],
        })
    except Exception:
        logger.exception("query_evolution_history_tool failed")
        raise


@mcp.tool(
    description=(
        "Regenerate session_summary memories from raw JSONL transcripts. "
        "Reads transcripts from transcript_root (default ~/.claude/projects/), "
        "finds matching sessions in the DB, and re-summarizes using the LLM. "
        "Use dry_run=True (default) to preview the plan without making changes. "
        "Set delete_orphans=True to delete session summaries with no matching transcript. "
        "Returns JSON with regenerated_count, orphan_count, transcript_missing_list, new_summary_ids."
    )
)
@logged_tool
async def regenerate_summaries_from_transcripts(
    scope: str | None = None,
    transcript_root: str = "~/.claude/projects/",
    dry_run: bool = True,
    delete_orphans: bool = False,
) -> str:
    """Regenerate session_summary memories from raw JSONL transcripts."""
    from open_brain.regenerate import RegenerateParams, regenerate_summaries

    dl = get_dl()
    params = RegenerateParams(
        scope=scope,
        transcript_root=transcript_root,
        dry_run=dry_run,
        delete_orphans=delete_orphans,
    )
    try:
        result = await regenerate_summaries(dl, params)
    except Exception:
        logger.exception("regenerate_summaries_from_transcripts failed")
        raise

    return json.dumps({
        "regenerated_count": result.regenerated_count,
        "orphan_count": result.orphan_count,
        "transcript_missing_list": result.transcript_missing_list,
        "new_summary_ids": result.new_summary_ids,
        "failures": result.failures,
        "plan": [
            {
                "session_ref": p.session_ref,
                "existing_memory_ids": p.existing_memory_ids,
                "transcript_found": p.transcript_found,
                "transcript_path": p.transcript_path,
                "transcript_turn_count": p.transcript_turn_count,
                "action": p.action,
            }
            for p in result.plan
        ],
        "dry_run": dry_run,
    })


@mcp.tool(
    description=(
        "Create a typed semantic relationship between two memories. "
        f"Valid link_types: {', '.join(sorted(VALID_LINK_TYPES))}. "
        "Returns the relationship id. "
        "Params: source_id (int), target_id (int), link_type (str), metadata (dict, optional)"
    )
)
@logged_tool
async def create_relationship(
    source_id: int,
    target_id: int,
    link_type: str,
    metadata: dict | None = None,
) -> str:
    """Create a typed relationship between two memories."""
    dl = get_dl()
    rel_id = await dl.create_relationship(
        source_id=source_id,
        target_id=target_id,
        link_type=link_type,
        metadata=metadata,
    )
    return json.dumps({"id": rel_id, "source_id": source_id, "target_id": target_id, "link_type": link_type})


@mcp.tool(
    description=(
        "Traverse the memory relationship graph starting from an anchor memory. "
        "Uses iterative BFS up to the specified depth. "
        f"Valid link_types: {', '.join(sorted(VALID_LINK_TYPES))}. "
        "Params: anchor_id (int), link_types (list[str]), depth (int, default 1), "
        "direction ('outbound'|'inbound'|'both', default 'outbound'). "
        "Returns list of {id, link_type, depth, source_id, target_id}."
    )
)
@logged_tool
async def traverse_relationships(
    anchor_id: int,
    link_types: list[str],
    depth: int = 1,
    direction: str = "outbound",
) -> str:
    """Traverse the memory relationship graph."""
    dl = get_dl()
    results = await dl.traverse(
        anchor_id=anchor_id,
        link_types=link_types,
        depth=depth,
        direction=direction,
    )
    return json.dumps({"results": results, "count": len(results)})


@app.delete("/api/memories")
async def api_delete_memories(request: Request) -> JSONResponse:
    """Delete memories by IDs or by filter (project + type + before).

    Body: {"ids": [1,2,3]} or {"project": "x", "type": "discovery", "before": "2026-03-01"}
    At least one filter is required.
    """
    body = await request.json()

    params = DeleteParams(
        ids=body.get("ids"),
        project=body.get("project"),
        type=body.get("type"),
        before=body.get("before"),
    )

    if params.ids is None and not params.project and not params.type and not params.before:
        return JSONResponse(
            {"error": "At least one filter (ids, project, type, before) is required"},
            status_code=400,
        )

    dl = get_dl()
    try:
        result = await dl.delete_memories(params)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"deleted": result.deleted})


@app.get("/api/context")
async def api_context(
    project: str | None = None,
    limit: int = 50,
    since: str | None = None,
    format: str = "markdown",
) -> Response:
    """Get recent memory context.

    since: ISO date/datetime or Unix epoch — only return memories created after this point.
    format=json returns structured data, format=markdown returns legacy table.
    """
    dl = get_dl()

    # Normalize since parameter (accept epoch or ISO)
    date_start = None
    if since:
        try:
            # If it looks like a Unix epoch (all digits), convert to ISO
            if since.strip().isdigit():
                from datetime import datetime, timezone
                date_start = datetime.fromtimestamp(int(since), tz=timezone.utc).isoformat()
            else:
                date_start = since
        except Exception:
            date_start = since  # Pass through, let DB handle validation

    # Fetch session summaries (stored as memories with obs_type=session_summary)
    sessions_result = await dl.search(
        SearchParams(obs_type="session_summary", project=project, limit=3, order_by=None, date_start=date_start)
    )

    # Fetch recent non-session observations
    result = await dl.search(
        SearchParams(project=project, limit=limit, order_by=None, date_start=date_start)
    )
    non_session = [m for m in result.results if m.type != "session_summary"]

    if format == "json":
        return JSONResponse({
            "sessions": [
                {
                    "title": m.title,
                    "narrative": m.narrative,
                    "content": m.content,
                    "created_at": str(m.created_at) if m.created_at else None,
                }
                for m in sessions_result.results
            ],
            "observations": [
                {
                    "type": m.type,
                    "title": m.title,
                    "narrative": m.narrative,
                    "created_at": str(m.created_at) if m.created_at else None,
                }
                for m in non_session[:20]
            ],
        })

    # Legacy markdown format
    lines = []
    if sessions_result.results:
        lines.append("## Recent Sessions\n")
        for s in sessions_result.results[:3]:
            title = s.title or "Session"
            body = s.narrative or (s.content or "")[:200]
            lines.append(f"- **{title}**: {body}")
        lines.append("")

    if non_session:
        lines.append("## Recent Observations\n")
        lines.append("| Type | Title | When |")
        lines.append("|------|-------|------|")
        for m in non_session[:30]:
            type_label = m.type or "observation"
            title = (m.title or m.content[:60])[:60]
            when = m.created_at[:10] if m.created_at else "?"
            lines.append(f"| {type_label} | {title} | {when} |")
        lines.append("")

    if not lines:
        return Response(content="", media_type="text/markdown")

    md = "\n".join(lines)
    return Response(content=md, media_type="text/markdown")


@app.get("/api/wake_up_pack")
async def api_wake_up_pack(
    token_budget: int = 500,
    project: str | None = None,
    format: str = "markdown",
    profile: str = "compatibility",
) -> Response:
    """Get session start wake-up pack (for SessionStart hook).

    Defaults preserve legacy markdown + ``text/markdown`` under the constrained
    compatibility profile. The SessionStart hook opts into
    ``format=envelope&profile=claude-wake-up`` explicitly.
    """
    from open_brain.retrieval_contract import (
        PROFILE_NAMES,
        RetrievalContractValidationError,
    )
    from open_brain.wake_up import build_wake_up_pack

    allowed_formats = {"markdown", "envelope"}
    if format not in allowed_formats:
        return Response(
            content=json.dumps(
                {
                    "error": "invalid_wake_up_format",
                    "message": f"format must be one of {sorted(allowed_formats)}",
                }
            ),
            status_code=400,
            media_type="application/json",
        )
    if profile not in PROFILE_NAMES:
        return Response(
            content=json.dumps(
                {
                    "error": "invalid_wake_up_profile",
                    "message": f"profile must be one of {sorted(PROFILE_NAMES)}",
                }
            ),
            status_code=400,
            media_type="application/json",
        )

    dl = get_dl()
    memories = await dl.get_wake_up_memories(project=project)
    work_object = {"kind": "project", "id": project or "wake-up"}
    contract = {"profile": profile, "work_object": work_object}
    projection = await fetch_promotion_projections([m.id for m in memories])
    try:
        if format == "markdown":
            result = build_wake_up_pack(
                memories,
                token_budget,
                retrieval_contract=contract,
                work_object=work_object,
                promotion_projection=projection,
            )
            return Response(content=result, media_type="text/markdown")

        envelope = build_wake_up_pack(
            memories,
            token_budget,
            retrieval_contract=contract,
            work_object=work_object,
            as_envelope=True,
            promotion_projection=projection,
        )
        return Response(content=envelope, media_type="text/plain")
    except RetrievalContractValidationError as exc:
        return Response(
            content=json.dumps({"error": exc.code, "message": str(exc)}),
            status_code=400,
            media_type="application/json",
        )


# Mount MCP sub-app AFTER all routes (mount at "/" catches everything)
app.mount("/", _mcp_app)


def create_app() -> FastAPI:
    """Factory function for the FastAPI app."""
    return app


if __name__ == "__main__":
    import uvicorn

    config = get_config()
    uvicorn.run(app, host="0.0.0.0", port=config.PORT)
