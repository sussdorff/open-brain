"""Tests for caller-reported metadata.execution_context (cognovis/open-brain#35)."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "hooks" / "scripts"))
import session_end_summary  # noqa: E402

import open_brain.cli.main as cli_main  # noqa: E402
import open_brain.session_learning_analysis as analysis  # noqa: E402
from open_brain.capture_router import classify_and_extract  # noqa: E402
from open_brain.data_layer.interface import SaveMemoryResult  # noqa: E402
from open_brain.data_layer.postgres import _metadata_with_origin_provenance  # noqa: E402
from open_brain.epistemic_provenance import ensure_epistemic_provenance  # noqa: E402
from open_brain.memory_promotion import compute_origin_attestation_digest  # noqa: E402


# ─── AC1: ob save --model / --harness ─────────────────────────────────────────


async def _save_kwargs(argv: list[str]) -> dict:
    args = cli_main._build_parser().parse_args(argv)
    with patch("open_brain.cli.main.call_tool", new_callable=AsyncMock) as mock_call:
        mock_call.return_value = {"id": 1}
        await cli_main._cmd_save(args)
    tool, kwargs = mock_call.call_args.args
    assert tool == "save_memory"
    return kwargs


_SAVE_BASE = [
    "save",
    "Session text",
    "--type",
    "session_summary",
    "--source-ref",
    "agent-session:claude:s-1",
]
_PROVENANCE = {"producer": "ob-cli", "source_ref": "agent-session:claude:s-1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (
            ["--model", "claude-opus-5-5", "--harness", "claude-code"],
            {"model_id": "claude-opus-5-5", "harness": "claude-code"},
        ),
        (["--model", " claude-opus-5-5 "], {"model_id": "claude-opus-5-5"}),
        (["--harness", "codex"], {"harness": "codex"}),
    ],
)
async def test_save_attaches_execution_context(extra: list[str], expected: dict) -> None:
    kwargs = await _save_kwargs(_SAVE_BASE + extra)

    assert kwargs["metadata"] == {"execution_context": expected}
    assert kwargs["provenance"] == _PROVENANCE


@pytest.mark.asyncio
async def test_save_without_flags_omits_metadata() -> None:
    kwargs = await _save_kwargs(_SAVE_BASE)

    assert "metadata" not in kwargs
    assert kwargs["provenance"] == _PROVENANCE


@pytest.mark.parametrize("flag", ["--model", "--harness"])
def test_save_rejects_blank_execution_context_values(flag: str) -> None:
    with pytest.raises(SystemExit):
        cli_main._build_parser().parse_args(_SAVE_BASE + [flag, "   "])


# ─── AC2: /api/session-end and the SessionEnd hook ────────────────────────────


class _AsyncCtx:
    def __init__(self, value):
        self._value = value

    async def __aenter__(self):
        return self._value

    async def __aexit__(self, *exc):
        return False


async def _run_session_end(body: dict) -> MagicMock:
    dl = AsyncMock()
    dl.save_memory.return_value = SaveMemoryResult(id=7, message="Memory saved")
    conn = AsyncMock()
    conn.fetchrow = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=_AsyncCtx(conn))
    summary = {"title": "T", "content": "C", "narrative": None}
    with (
        patch("open_brain.session_summary.get_pool", return_value=pool),
        patch("open_brain.session_summary.get_dl", return_value=dl),
        patch("open_brain.session_summary.llm_complete", new_callable=AsyncMock, return_value="{}"),
        patch("open_brain.session_summary.parse_llm_json", return_value=summary),
    ):
        from open_brain.server import _process_session_end

        await _process_session_end(body)
    dl.save_memory.assert_called_once()
    return dl.save_memory.call_args.args[0]


_SESSION_BODY = {
    "session_id": "sess-ec",
    "project": "open-brain",
    "turns": [{"type": "user", "content": "hello", "isMeta": False}],
    "reason": "stop",
}


@pytest.mark.asyncio
async def test_session_end_persists_execution_context() -> None:
    params = await _run_session_end(
        {**_SESSION_BODY, "model_id": "claude-opus-5-5", "harness": "claude-code"}
    )

    assert params.metadata["execution_context"] == {
        "model_id": "claude-opus-5-5",
        "harness": "claude-code",
    }
    assert params.metadata["source"] == "session-end-hook"
    assert params.provenance == {
        "producer": "session-end-hook",
        "source_ref": "agent-session:claude:sess-ec",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [{}, {"model_id": "  ", "harness": None}, {"model_id": 42, "harness": ["x"]}],
)
async def test_session_end_without_execution_context_is_unchanged(extra: dict) -> None:
    params = await _run_session_end({**_SESSION_BODY, **extra})

    assert params.metadata == {"source": "session-end-hook", "reason": "stop", "turn_count": 1}


@pytest.mark.asyncio
async def test_session_end_keeps_only_present_execution_context_key() -> None:
    params = await _run_session_end({**_SESSION_BODY, "harness": "claude-code"})

    assert params.metadata["execution_context"] == {"harness": "claude-code"}


def _hook_payload(tmp_path: Path, monkeypatch, hook_data: dict, transcript: list[dict]) -> dict:
    transcript_file = tmp_path / "transcript.jsonl"
    transcript_file.write_text("\n".join(json.dumps(line) for line in transcript) + "\n")
    hook_data = {
        "session_id": "sess-hook",
        "cwd": str(tmp_path),
        "reason": "other",
        "transcript_path": str(transcript_file),
        **hook_data,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hook_data)))
    sent: list[dict] = []

    def fake_urlopen(request, timeout):
        sent.append(json.loads(request.data.decode("utf-8")))

    with (
        patch.object(
            session_end_summary,
            "load_config",
            return_value={"server_url": "http://ob.test", "api_key": "k"},
        ),
        patch.object(session_end_summary, "resolve_project", return_value="open-brain"),
        patch.object(session_end_summary.urllib.request, "urlopen", side_effect=fake_urlopen),
    ):
        session_end_summary.main()
    assert len(sent) == 1
    return sent[0]


_TURN = {"type": "user", "content": "please fix it", "isMeta": False}


def test_hook_forwards_model_from_payload_and_harness_from_env(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("OPEN_BRAIN_MODEL_ID", raising=False)
    monkeypatch.setenv("OPEN_BRAIN_HARNESS", "claude-code-t3")

    payload = _hook_payload(tmp_path, monkeypatch, {"model": "claude-opus-5-5"}, [_TURN])

    assert payload["model_id"] == "claude-opus-5-5"
    assert payload["harness"] == "claude-code-t3"


_CLAUDE_TRANSCRIPT = [
    {"type": "user", "message": {"role": "user", "content": "Please fix the installer."}},
    {
        "type": "assistant",
        "message": {
            "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": "Looking."}, {"type": "tool_use", "name": "Bash"}],
        },
    },
    {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
    {
        "type": "assistant",
        "message": {"model": "claude-opus-5-5", "content": [{"type": "text", "text": "Fixed."}]},
    },
    {"type": "assistant", "message": {"model": "<synthetic>", "content": []}},
]


def test_hook_reads_claude_transcript_turns_and_model(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("OPEN_BRAIN_MODEL_ID", raising=False)
    monkeypatch.delenv("OPEN_BRAIN_HARNESS", raising=False)

    payload = _hook_payload(tmp_path, monkeypatch, {}, _CLAUDE_TRANSCRIPT)

    assert payload["model_id"] == "claude-opus-5-5"
    assert payload["harness"] == "claude-code"
    assert payload["turns"] == [
        {"type": "user", "content": "Please fix the installer.", "isMeta": False},
        {"type": "assistant", "content": "Looking.\n[tool: Bash]", "isMeta": False},
        {"type": "assistant", "content": "Fixed.", "isMeta": False},
    ]


@pytest.mark.asyncio
async def test_hook_payload_from_claude_transcript_reaches_save_memory(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.delenv("OPEN_BRAIN_MODEL_ID", raising=False)
    monkeypatch.delenv("OPEN_BRAIN_HARNESS", raising=False)
    payload = _hook_payload(tmp_path, monkeypatch, {}, _CLAUDE_TRANSCRIPT)

    params = await _run_session_end(payload)

    assert params.metadata["execution_context"] == {
        "model_id": "claude-opus-5-5",
        "harness": "claude-code",
    }
    assert params.metadata["turn_count"] == 3


def test_hook_env_model_wins_over_transcript(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OPEN_BRAIN_MODEL_ID", "env-model")
    transcript = [_TURN, {"type": "assistant", "message": {"model": "transcript-model"}}]

    payload = _hook_payload(tmp_path, monkeypatch, {}, transcript)

    assert payload["model_id"] == "env-model"


def test_hook_omits_model_when_unavailable(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("OPEN_BRAIN_MODEL_ID", raising=False)

    payload = _hook_payload(tmp_path, monkeypatch, {"model": {"display_name": "x"}}, [_TURN])

    assert "model_id" not in payload
    assert payload["turns"] == [_TURN]


# ─── AC3: digest orthogonality and session_summary preservation ───────────────


def test_execution_context_does_not_enter_origin_attestation_digest() -> None:
    origin = {"producer": "session-end-hook", "source_ref": "agent-session:claude:s-1"}
    without = {"provenance": {"origin": origin}, "ingestion_route": "save_memory"}
    with_context = {
        **without,
        "execution_context": {"model_id": "claude-opus-5-5", "harness": "claude-code"},
    }

    digests = [
        compute_origin_attestation_digest(
            memory_id=11,
            producer=meta["provenance"]["origin"]["producer"],
            source_ref=meta["provenance"]["origin"]["source_ref"],
            ingestion_route=meta["ingestion_route"],
        )
        for meta in (without, with_context)
    ]

    assert digests[0] == digests[1]


@pytest.mark.asyncio
async def test_session_summary_write_path_preserves_execution_context() -> None:
    context = {"model_id": "claude-opus-5-5", "harness": "claude-code"}
    metadata = ensure_epistemic_provenance({"source": "session-close", "execution_context": context})

    routed = await classify_and_extract(
        "Session summary text", existing_metadata=metadata, memory_type="session_summary"
    )

    assert routed["execution_context"] == context
    assert routed == metadata

    origin = {"producer": "session-close", "source_ref": "agent-session:claude:s-1"}
    stored = _metadata_with_origin_provenance(routed, origin)
    assert stored["execution_context"] == context
    assert stored["provenance"]["origin"] == origin
    assert "execution_context" not in stored["provenance"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"execution_context": {"model_id": "claude-opus-5-5", "harness": "claude-code"}},
         {"model_id": "claude-opus-5-5", "harness": "claude-code"}),
        ({"source": "session-end-hook"}, None),
        ({"execution_context": "not-an-object"}, None),
    ],
)
async def test_regeneration_keeps_existing_execution_context(
    tmp_path, metadata: dict, expected: dict | None
) -> None:
    from open_brain.data_layer.interface import SearchResult
    from open_brain.regenerate import RegenerateParams, regenerate_summaries

    transcript_dir = tmp_path / "proj"
    transcript_dir.mkdir()
    (transcript_dir / "session-ec.jsonl").write_text(
        '{"type":"user","isMeta":false,"message":{"content":"work"}}\n'
    )
    memory = MagicMock()
    memory.session_ref = "session-ec"
    memory.id = 55
    memory.metadata = metadata
    dl = AsyncMock()
    dl.search = AsyncMock(return_value=SearchResult(results=[memory], total=1))

    with patch(
        "open_brain.regenerate.summarize_transcript_turns",
        new_callable=AsyncMock,
        return_value=200,
    ) as summarize:
        await regenerate_summaries(
            dl, RegenerateParams(transcript_root=str(tmp_path), dry_run=False)
        )

    assert summarize.call_args.kwargs["execution_context"] == expected


# ─── AC4: per-cluster execution_context distribution ──────────────────────────


def _summary(memory_id: int, model_id: str | None, harness: str | None) -> analysis.SessionSummary:
    return analysis.SessionSummary(
        id=memory_id,
        title="Session",
        content="Content",
        narrative=None,
        project="open-brain",
        source="session-close",
        session_ref=f"s-{memory_id}",
        created_at="2026-11-01T00:00:00+00:00",
        model_id=model_id,
        harness=harness,
    )


def _learning(candidate_id: str, source_memory_id: int) -> analysis.LearningCandidate:
    return analysis.LearningCandidate(
        candidate_id=candidate_id,
        source_memory_id=source_memory_id,
        source_session_ref=f"s-{source_memory_id}",
        source_project="open-brain",
        kind=analysis.CandidateKind.LEARNING,
        statement="Append-only installers create duplicate registrations.",
        evidence=["duplicate hook entries"],
        confidence=0.9,
        generalizable=True,
    )


def test_report_counts_execution_context_per_cluster_with_unknown_fallback() -> None:
    summaries = [
        _summary(1, "claude-opus-5-5", "claude-code"),
        _summary(2, "claude-opus-5-5", None),
        _summary(3, None, None),
        _summary(4, "gpt-sol", "codex"),
    ]
    candidates = [_learning("1-1", 1), _learning("2-1", 2), _learning("3-1", 3), _learning("4-1", 4)]
    clusters = [
        analysis._make_cluster(1, candidates[:3], "Reconcile installers.", "same"),
        analysis._make_cluster(2, candidates[3:], "Other learning.", "single"),
    ]

    report = analysis.build_analysis_report(summaries, candidates, clusters)

    active = report["queues"]["reviewable_learning_clusters"][0]
    assert active["execution_context"] == {
        "by_model": {"claude-opus-5-5": 2, "unknown": 1},
        "by_harness": {"claude-code": 1, "unknown": 2},
    }
    held = report["queues"]["held_learning_clusters"][0]
    assert held["execution_context"] == {
        "by_model": {"gpt-sol": 1},
        "by_harness": {"codex": 1},
    }
    assert summaries[0].model_id == "claude-opus-5-5"

    rendered = cli_main._render_learning_analysis(report)
    assert (
        "  Session execution context: models claude-opus-5-5=2, unknown=1; "
        "harnesses claude-code=1, unknown=2"
    ) in rendered
    assert "harnesses codex=1" in rendered


def test_renderer_skips_execution_context_for_stored_runs_without_it() -> None:
    report = {
        "counts": {"reviewable_learning_clusters": 1},
        "queues": {
            "reviewable_learning_clusters": [
                {"canonical_learning": "Old run", "source_memory_ids": [1], "review_key": "k"}
            ]
        },
    }

    assert "Session execution context" not in cli_main._render_learning_analysis(report)


def test_renderer_escapes_control_characters_in_labels() -> None:
    report = {
        "counts": {"held_learning_clusters": 1},
        "queues": {
            "held_learning_clusters": [
                {
                    "canonical_learning": "Held",
                    "source_memory_ids": [1],
                    "execution_context": {
                        "by_model": {"evil\x1b[2Jmodel": 1},
                        "by_harness": {"line\nbreak": 1},
                    },
                }
            ]
        },
    }

    rendered = cli_main._render_learning_analysis(report)

    assert "\x1b" not in rendered
    assert "models evil\\x1b[2Jmodel=1; harnesses line\\nbreak=1" in rendered


@pytest.mark.asyncio
async def test_fetch_reads_execution_context_columns_read_only() -> None:
    row = {
        "id": 5,
        "title": None,
        "content": "c",
        "narrative": None,
        "project": "open-brain",
        "source": "session-end-hook",
        "session_ref": "s-5",
        "created_at": "2026-11-01T00:00:00+00:00",
        "model_id": " claude-opus-5-5 ",
        "harness": "",
    }
    conn = AsyncMock()
    conn.fetch.return_value = [row]
    conn.transaction = MagicMock(return_value=_AsyncCtx(None))
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=_AsyncCtx(conn))

    with patch.object(analysis, "get_pool", new_callable=AsyncMock, return_value=pool):
        result = await analysis.fetch_session_summaries(limit=5)

    conn.transaction.assert_called_once_with(isolation="repeatable_read", readonly=True)
    query = " ".join(conn.fetch.call_args.args[0].lower().split())
    assert "m.metadata->'execution_context'->>'model_id' as model_id" in query
    assert "m.metadata->'execution_context'->>'harness' as harness" in query
    assert result[0].model_id == "claude-opus-5-5"
    assert result[0].harness is None
    assert "model_id" not in result[0].prompt_payload()
