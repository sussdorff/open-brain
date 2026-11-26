"""Unit tests for default LLM model settings and disable_reasoning propagation."""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from open_brain.config import Config
from open_brain.ingest.adapters.email_imap import IMAPEmailIngestor
from open_brain.ingest.adapters.transcript import TranscriptIngestor
from open_brain.people.models import MatchCandidate, MatchDecision
from open_brain.ingest.extract import extract_from_transcript


def test_config_default_llm_models(monkeypatch):
    """Config defaults LLM_MODEL and EMAIL_EXTRACTION_MODEL to claude-haiku-5-5."""
    for key in list(os.environ):
        if key.upper() in {"LLM_MODEL", "EMAIL_EXTRACTION_MODEL"}:
            monkeypatch.delenv(key, raising=False)
    cfg = Config(
        _env_file=None,
        DATABASE_URL="postgresql://user:pass@localhost:5432/open_brain",
        MCP_SERVER_URL="https://brain.example.com",
        AUTH_USER="user",
        AUTH_PASSWORD="password123",
        JWT_SECRET="a" * 32,
        VOYAGE_API_KEY="voyage-test-key",
    )
    assert cfg.LLM_MODEL == "claude-haiku-5-5"
    assert cfg.EMAIL_EXTRACTION_MODEL == "claude-haiku-5-5"


def test_imap_ingestor_default_extraction_model():
    """IMAPEmailIngestor defaults extraction_model to claude-haiku-5-5."""
    ingestor = IMAPEmailIngestor()
    assert ingestor._extraction_model == "claude-haiku-5-5"


@pytest.mark.asyncio
async def test_extract_from_transcript_disables_reasoning():
    """extract_from_transcript passes disable_reasoning=True to llm_complete."""
    mock_llm = AsyncMock(
        return_value='{"attendees": ["Alice"], "mentioned_people": [], "topics": ["Sync"], "follow_up_tasks": []}'
    )
    with patch("open_brain.ingest.extract.llm_complete", mock_llm):
        result = await extract_from_transcript("Alice: Let's sync tomorrow.")

    assert result["attendees"] == ["Alice"]
    mock_llm.assert_awaited_once()
    assert mock_llm.await_args.kwargs["disable_reasoning"] is True


@pytest.mark.asyncio
async def test_transcript_dedup_confirm_disables_reasoning():
    """TranscriptIngestor._llm_dedup_confirm passes disable_reasoning=True to llm_complete."""
    ingestor = TranscriptIngestor(data_layer=MagicMock())
    target = MatchCandidate(
        memory_id=1,
        member_name="Alice Brown",
        member_org="Acme",
        confidence=0.8,
        aliases=[],
    )
    preliminary = MatchDecision(
        action="llm_confirm",
        target=target,
        runners_up=[],
        rationale="subset match",
    )
    mock_llm = AsyncMock(return_value='{"confirmed": true}')
    mock_cfg = MagicMock()
    mock_cfg.LLM_MODEL = "openai/gpt-6-luna"

    with (
        patch("open_brain.ingest.adapters.transcript.llm_complete", mock_llm),
        patch("open_brain.ingest.adapters.transcript.get_config", return_value=mock_cfg),
    ):
        confirmed = await ingestor._llm_dedup_confirm("Alice", preliminary)

    assert confirmed is True
    mock_llm.assert_awaited_once()
    assert mock_llm.await_args.kwargs["disable_reasoning"] is True


@pytest.mark.asyncio
async def test_email_extract_summary_disables_reasoning():
    """IMAPEmailIngestor._extract_summary passes disable_reasoning=True to llm_complete."""
    ingestor = IMAPEmailIngestor(extraction_model="openai/gpt-6-luna")
    mock_llm = AsyncMock(return_value='{"summary": "Project kickoff scheduled."}')

    with patch("open_brain.ingest.adapters.email_imap.llm_complete", mock_llm):
        summary = await ingestor._extract_summary(
            subject="Kickoff",
            from_addr="alice@example.com",
            date="2026-11-26",
            body="Let's meet tomorrow for kickoff.",
        )

    assert summary == "Project kickoff scheduled."
    mock_llm.assert_awaited_once()
    assert mock_llm.await_args.kwargs["disable_reasoning"] is True
