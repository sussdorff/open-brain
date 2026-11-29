#!/usr/bin/env python3
"""SessionEnd hook: read transcript, filter turns, POST to /api/session-end.

This is a safety-net writer: it fires on every SessionEnd and sends filtered
transcript turns to the server for async summarization. The server performs
dedup so re-fires are harmless.
"""

import json
import logging
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from config import load_config, resolve_project

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger("session-end-summary")

# Reasons that should NOT trigger a session summary
_SKIP_REASONS = {"clear", "resume", "logout", "bypass_permissions_disabled"}

# This script is registered only by hooks/hooks.json (Claude Code); Codex uses
# codex_session_summary.py. OPEN_BRAIN_HARNESS overrides it for wrappers.
_HARNESS = "claude-code"


# The hook runs without the open_brain package, so it cannot import
# open_brain.execution_context; the server normalizes the values again.
def _text(value: object) -> str | None:
    """Return a stripped non-empty string, else None."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _transcript_model(lines: list[str]) -> str | None:
    """Return the model of the last real assistant entry in a raw transcript."""
    for raw in reversed(lines):
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        message = entry.get("message")
        model = _text(message.get("model")) if isinstance(message, dict) else None
        if model and model != "<synthetic>":
            return model
    return None


def _execution_context(hook_data: dict, lines: list[str]) -> dict:
    """Collect optional model_id/harness: hook payload, then env, then transcript."""
    model_id = (
        _text(hook_data.get("model"))
        or _text(hook_data.get("model_id"))
        or _text(os.environ.get("OPEN_BRAIN_MODEL_ID"))
        or _transcript_model(lines)
    )
    harness = (
        _text(hook_data.get("harness"))
        or _text(os.environ.get("OPEN_BRAIN_HARNESS"))
        or _HARNESS
    )
    context = {"harness": harness}
    if model_id:
        context["model_id"] = model_id
    return context


def _filter_turns(lines: list[str]) -> list[dict]:
    """Parse JSONL lines and filter to valid user/assistant turns."""
    turns = []
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") not in ("user", "assistant"):
            continue
        if entry.get("isMeta") is True:
            continue
        content = _turn_content(entry)
        if not content:
            continue
        turns.append({"type": entry["type"], "content": content, "isMeta": False})
    return turns


def _turn_content(entry: dict) -> str | None:
    """Return a turn's text: flat `content`, else Claude Code's `message.content`.

    List content keeps text blocks and names tool calls, as the server's
    `_resolve_turn_content` does; anything else yields None.
    """
    raw = entry.get("content")
    if raw is None:
        message = entry.get("message")
        raw = message.get("content") if isinstance(message, dict) else None
    if isinstance(raw, str):
        return raw or None
    if not isinstance(raw, list):
        return None
    parts = []
    for block in raw:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif block.get("type") == "tool_use":
            parts.append(f"[tool: {block.get('name', '')}]")
    return "\n".join(part for part in parts if part) or None


def main() -> None:
    config = load_config()
    if config is None:
        print(json.dumps({"continue": True}))
        return

    # Read hook data from stdin
    try:
        raw = sys.stdin.read()
        hook_data = json.loads(raw) if raw.strip() else {}
    except Exception:
        hook_data = {}

    session_id = hook_data.get("session_id", "")
    cwd = hook_data.get("cwd", "")
    reason = hook_data.get("reason", "")
    transcript_path = hook_data.get("transcript_path", "")

    # Skip non-meaningful session ends
    if reason in _SKIP_REASONS:
        print(json.dumps({"continue": True}))
        return

    # Detect project
    project = resolve_project(config, cwd or None)

    # Read transcript
    if not transcript_path:
        print(json.dumps({"continue": True}))
        return

    transcript_file = Path(transcript_path)
    if not transcript_file.exists():
        logger.warning("session-end-summary: transcript not found: %s", transcript_path)
        print(json.dumps({"continue": True}))
        return

    try:
        lines = transcript_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        logger.warning("session-end-summary: failed to read transcript: %s", exc)
        print(json.dumps({"continue": True}))
        return

    turns = _filter_turns(lines)
    if not turns:
        print(json.dumps({"continue": True}))
        return

    # POST to /api/session-end (fire-and-forget)
    url = f"{config['server_url'].rstrip('/')}/api/session-end"
    payload = {
        "session_id": session_id,
        "project": project,
        "turns": turns,
        "reason": reason,
        "transcript_path": transcript_path,
        **_execution_context(hook_data, lines),
    }

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-API-Key": config.get("api_key", ""),
        },
        method="POST",
    )

    try:
        urllib.request.urlopen(req, timeout=10)
    except Exception:
        pass  # Fire-and-forget — never block the session

    print(json.dumps({"continue": True}))


def run() -> None:
    """Run the non-security hook with a fail-open process boundary."""
    try:
        main()
    except Exception as exc:
        logger.warning("session-end-summary: unexpected hook failure: %s", exc)
        print(json.dumps({"continue": True}))


if __name__ == "__main__":
    run()
