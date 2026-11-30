"""Closed coverage ledger per declared disk root.

A discovered entry is every non-directory entry the walker lists plus every
directory it does not descend into (pruned by rule or unreadable). Each
discovered entry has exactly one outcome: ``indexed``, ``excluded_by_rule`` or
``failed_with_reason``. The ledger is closed when ``unknown == 0``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import Any


class LedgerError(ValueError):
    """Raised when a coverage ledger is not closed."""


@dataclass(frozen=True)
class CoverageLedger:
    root_id: str
    root_path: str
    host: str
    snapshot_at: str | None
    source_offline: bool
    discovered: int
    indexed: int
    excluded_by_rule: int
    failed_with_reason: int
    excluded_by_reason: dict[str, int] = field(default_factory=dict)
    failed_by_reason: dict[str, int] = field(default_factory=dict)
    snapshot_age_seconds: float | None = None

    @property
    def unknown(self) -> int:
        return self.discovered - (self.indexed + self.excluded_by_rule + self.failed_with_reason)

    def with_age(self, now: datetime | None = None) -> CoverageLedger:
        if self.snapshot_at is None:
            return self
        moment = now or datetime.now(UTC)
        age = (moment - datetime.fromisoformat(self.snapshot_at)).total_seconds()
        return replace(self, snapshot_age_seconds=max(age, 0.0))

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["unknown"] = self.unknown
        return payload


def check_ledger(ledger: CoverageLedger) -> None:
    """Raise LedgerError unless the ledger is closed and internally consistent."""
    problems: list[str] = []
    if ledger.unknown != 0:
        problems.append(f"unknown={ledger.unknown} (must be 0)")
    if sum(ledger.excluded_by_reason.values()) != ledger.excluded_by_rule:
        problems.append("excluded_by_reason does not sum to excluded_by_rule")
    if sum(ledger.failed_by_reason.values()) != ledger.failed_with_reason:
        problems.append("failed_by_reason does not sum to failed_with_reason")
    if ledger.snapshot_at is None:
        problems.append("no snapshot recorded")
    if min(ledger.discovered, ledger.indexed, ledger.excluded_by_rule, ledger.failed_with_reason) < 0:
        problems.append("negative count")
    if problems:
        raise LedgerError(f"root {ledger.root_id!r}: " + "; ".join(problems))
