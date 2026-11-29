"""Caller-reported execution context (``metadata.execution_context``).

Operational metadata naming the model and harness that ran the session a memory
came from. It sits beside ``metadata.provenance`` and never feeds origin
attestation, epistemic labels or promotion authority.
"""

from __future__ import annotations

from typing import Any

EXECUTION_CONTEXT_KEYS: tuple[str, ...] = ("model_id", "harness")


def build_execution_context(
    model_id: Any = None, harness: Any = None
) -> dict[str, str] | None:
    """Return ``{"model_id", "harness"}`` with only non-blank string values, or None."""
    context: dict[str, str] = {}
    for key, value in zip(EXECUTION_CONTEXT_KEYS, (model_id, harness)):
        if isinstance(value, str) and value.strip():
            context[key] = value.strip()
    return context or None
