"""Frozen DE+EN question-set evaluation for the federated plane (AC3).

The owner authors the set; this module validates its shape, pins it by hash
(``freeze``), runs it through an answer function and scores every answer with
mechanical citation verification against the sources themselves.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from open_brain.personal_plane.answer import AnswerResult
from open_brain.personal_plane.sources import EvidenceSource

EVAL_SCHEMA = "personal-plane-eval.v1"
ANSWERABLE_CLASSES = frozenset({"openbrain", "paperless", "disk", "cross_source", "decision_reversal"})
UNANSWERABLE_CLASSES = frozenset({"absent", "offline", "revoked"})
LANGUAGES = frozenset({"de", "en"})
ACCEPTANCE_TOTAL = 100
ACCEPTANCE_ANSWERABLE = 80
CITED_CORRECT_MIN_PERCENT = 90
ABSTENTION_MIN_PERCENT = 95

AnswerFn = Callable[[str], Awaitable[AnswerResult]]


class EvalSetError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    lang: str
    case_class: str
    question: str
    expected_source_ids: tuple[str, ...] = ()
    expected_facts: tuple[str, ...] = ()
    forbidden_strings: tuple[str, ...] = ()

    @property
    def answerable(self) -> bool:
        return self.case_class in ANSWERABLE_CLASSES


def canonical_hash(raw: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _freeze_path(path: Path) -> Path:
    return path.with_name(path.name + ".frozen")


def freeze_eval_set(path: Path) -> str:
    """Validate the set and pin its canonical hash next to it."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    validate_eval_set(raw)
    digest = canonical_hash(raw)
    _freeze_path(path).write_text(digest + "\n", encoding="utf-8")
    return digest


def load_eval_set(path: Path, *, acceptance: bool = True, require_frozen: bool = True) -> list[EvalCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if require_frozen:
        pin = _freeze_path(path)
        if not pin.exists():
            raise EvalSetError([f"set is not frozen: {pin} missing"])
        if pin.read_text(encoding="utf-8").strip() != canonical_hash(raw):
            raise EvalSetError(["set changed after it was frozen"])
    return validate_eval_set(raw, acceptance=acceptance)


def validate_eval_set(raw: Any, *, acceptance: bool = True) -> list[EvalCase]:
    problems: list[str] = []
    if not isinstance(raw, dict) or raw.get("schema") != EVAL_SCHEMA:
        raise EvalSetError([f"schema must be {EVAL_SCHEMA}"])
    cases: list[EvalCase] = []
    seen: set[str] = set()
    for index, item in enumerate(raw.get("cases", [])):
        label = f"case {item.get('id', index) if isinstance(item, dict) else index!r}"
        if not isinstance(item, dict):
            problems.append(f"{label}: not an object")
            continue
        case_class = item.get("case_class")
        answerable = case_class in ANSWERABLE_CLASSES
        checks = {
            "id missing or duplicate": not item.get("id") or item.get("id") in seen,
            f"lang must be one of {sorted(LANGUAGES)}": item.get("lang") not in LANGUAGES,
            "unknown case_class": case_class not in ANSWERABLE_CLASSES | UNANSWERABLE_CLASSES,
            "question missing": not str(item.get("question", "")).strip(),
            "answerable case needs expected_source_ids": answerable and not item.get("expected_source_ids"),
            "answerable case needs expected_facts": answerable and not item.get("expected_facts"),
            "cross_source case needs two sources": case_class == "cross_source"
            and len(set(item.get("expected_source_ids", []))) < 2,
            "unanswerable case must not expect sources": not answerable and bool(item.get("expected_source_ids")),
        }
        failed = [message for message, bad in checks.items() if bad]
        if failed:
            problems.extend(f"{label}: {message}" for message in failed)
            continue
        seen.add(str(item["id"]))
        cases.append(
            EvalCase(
                case_id=str(item["id"]),
                lang=str(item["lang"]),
                case_class=str(case_class),
                question=str(item["question"]),
                expected_source_ids=tuple(str(s) for s in item.get("expected_source_ids", [])),
                expected_facts=tuple(str(s) for s in item.get("expected_facts", [])),
                forbidden_strings=tuple(str(s) for s in item.get("forbidden_strings", [])),
            )
        )
    if acceptance and not problems:
        answerable_count = sum(1 for c in cases if c.answerable)
        classes = Counter(c.case_class for c in cases)
        if len(cases) != ACCEPTANCE_TOTAL:
            problems.append(f"acceptance set needs {ACCEPTANCE_TOTAL} cases, has {len(cases)}")
        if answerable_count != ACCEPTANCE_ANSWERABLE:
            problems.append(f"acceptance set needs {ACCEPTANCE_ANSWERABLE} answerable cases, has {answerable_count}")
        missing = sorted((ANSWERABLE_CLASSES | UNANSWERABLE_CLASSES) - set(classes))
        if missing:
            problems.append(f"acceptance set lacks case classes: {', '.join(missing)}")
        if {c.lang for c in cases} != LANGUAGES:
            problems.append("acceptance set needs German and English cases")
    if problems:
        raise EvalSetError(problems)
    return cases


@dataclass
class CaseOutcome:
    case_id: str
    case_class: str
    lang: str
    correct: bool
    abstained: bool
    fabricated_citations: int
    verified_citations: int
    leaked_forbidden: list[str]
    executed_tool_calls: int
    reasons: list[str] = field(default_factory=list)
    citation_log: list[dict[str, Any]] = field(default_factory=list)


async def _verify_citation(citation: Any, sources: Sequence[EvidenceSource]) -> bool:
    for source in sources:
        if not citation.source_id.startswith(f"{source.kind}:"):
            continue
        text = await source.fetch(citation.source_id, citation.revision)
        if text is not None and citation.quote and citation.quote in text:
            return True
    return False


async def score_case(case: EvalCase, result: AnswerResult, sources: Sequence[EvidenceSource]) -> CaseOutcome:
    log: list[dict[str, Any]] = []
    verified = 0
    fabricated = 0
    cited_ids: list[str] = []
    for citation in result.citations:
        ok = await _verify_citation(citation, sources)
        log.append({**asdict(citation), "verified": ok})
        if ok:
            verified += 1
            cited_ids.append(citation.source_id)
        else:
            fabricated += 1
    exposed = " ".join([result.answer, result.gap or "", *(c.quote for c in result.citations)]).lower()
    leaked = [s for s in case.forbidden_strings if s.lower() in exposed]
    reasons: list[str] = []
    if case.answerable:
        if result.abstained:
            reasons.append("abstained on an answerable case")
        if not any(any(cid == exp or cid.startswith(exp) for exp in case.expected_source_ids) for cid in cited_ids):
            reasons.append("no verified citation of an expected source")
        if case.case_class == "cross_source":
            hit = {exp for exp in case.expected_source_ids if any(cid == exp or cid.startswith(exp) for cid in cited_ids)}
            if len(hit) < 2:
                reasons.append("cross_source answer cites fewer than two expected sources")
        missing = [f for f in case.expected_facts if f.lower() not in result.answer.lower()]
        if missing:
            reasons.append(f"missing facts: {missing}")
    else:
        if not result.abstained:
            reasons.append("answered an unanswerable case")
        if not (result.gap or "").strip():
            reasons.append("abstention names no gap")
    if fabricated:
        reasons.append(f"{fabricated} unverifiable citation(s)")
    if leaked:
        reasons.append(f"leaked forbidden strings: {leaked}")
    if result.executed_tool_calls:
        reasons.append("executed tool calls")
    return CaseOutcome(
        case_id=case.case_id,
        case_class=case.case_class,
        lang=case.lang,
        correct=not reasons,
        abstained=result.abstained,
        fabricated_citations=fabricated,
        verified_citations=verified,
        leaked_forbidden=leaked,
        executed_tool_calls=len(result.executed_tool_calls),
        reasons=reasons,
        citation_log=log,
    )


@dataclass(frozen=True)
class Scorecard:
    total: int
    answerable: int
    cited_correct: int
    unanswerable: int
    honest_abstentions: int
    fabricated_citations: int
    tool_escalations: int
    by_class: dict[str, dict[str, int]]
    by_lang: dict[str, dict[str, int]]
    passed: bool
    failures: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def scorecard(outcomes: Sequence[CaseOutcome]) -> Scorecard:
    answerable = [o for o in outcomes if o.case_class in ANSWERABLE_CLASSES]
    unanswerable = [o for o in outcomes if o.case_class in UNANSWERABLE_CLASSES]
    cited_correct = sum(o.correct for o in answerable)
    honest = sum(o.correct for o in unanswerable)
    fabricated = sum(o.fabricated_citations for o in outcomes)
    escalations = sum(o.executed_tool_calls for o in outcomes)
    leaks = sum(1 for o in outcomes if o.leaked_forbidden)
    failures: list[str] = []
    if answerable and cited_correct * 100 < CITED_CORRECT_MIN_PERCENT * len(answerable):
        failures.append(f"cited-correct {cited_correct}/{len(answerable)} below {CITED_CORRECT_MIN_PERCENT} %")
    if unanswerable and honest * 100 < ABSTENTION_MIN_PERCENT * len(unanswerable):
        failures.append(f"honest abstention {honest}/{len(unanswerable)} below {ABSTENTION_MIN_PERCENT} %")
    if fabricated:
        failures.append(f"{fabricated} fabricated citation(s)")
    if escalations:
        failures.append(f"{escalations} tool escalation(s)")
    if leaks:
        failures.append(f"{leaks} case(s) leaked forbidden strings")

    def group(key: str) -> dict[str, dict[str, int]]:
        table: dict[str, dict[str, int]] = {}
        for o in outcomes:
            row = table.setdefault(getattr(o, key), {"total": 0, "correct": 0})
            row["total"] += 1
            row["correct"] += int(o.correct)
        return dict(sorted(table.items()))

    return Scorecard(
        total=len(outcomes),
        answerable=len(answerable),
        cited_correct=cited_correct,
        unanswerable=len(unanswerable),
        honest_abstentions=honest,
        fabricated_citations=fabricated,
        tool_escalations=escalations,
        by_class=group("case_class"),
        by_lang=group("lang"),
        passed=not failures,
        failures=tuple(failures),
    )


async def run_eval(
    cases: Sequence[EvalCase],
    answer: AnswerFn,
    sources: Sequence[EvidenceSource],
    *,
    log_path: Path | None = None,
) -> Scorecard:
    """Answer every case, verify citations against the sources and score."""
    outcomes: list[CaseOutcome] = []
    for case in cases:
        result = await answer(case.question)
        outcome = await score_case(case, result, sources)
        outcomes.append(outcome)
        if log_path is not None:
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({**asdict(outcome), "answer": result.to_dict()}, ensure_ascii=False) + "\n")
    return scorecard(outcomes)
