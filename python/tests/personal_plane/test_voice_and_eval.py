"""Voice exemplar pack, draft-only generator, eval harness and blind pairs."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

from open_brain.personal_plane.answer import AnswerResult, Citation
from open_brain.personal_plane.authz import ConsumerPolicy, PolicyError
from open_brain.personal_plane.blind_pairs import (
    PAIRS_SCHEMA,
    BlindEvalError,
    make_sheet,
    score_sheet,
)
from open_brain.personal_plane.eval_harness import (
    EVAL_SCHEMA,
    CaseOutcome,
    EvalSetError,
    freeze_eval_set,
    load_eval_set,
    run_eval,
    scorecard,
    validate_eval_set,
)
from open_brain.personal_plane.voice import (
    PACK_SCHEMA,
    DraftRequest,
    VoicePackError,
    generate_baseline,
    generate_draft,
    load_voice_pack,
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _exemplar(i: int, register: str = "de-informal", **overrides) -> dict:
    text = overrides.pop("text", f"Hi Anna,\n\npasst {i}. Bis morgen!\n\nMalte")
    return {
        "id": f"ex{register}{i}",
        "register": register,
        "source_kind": "sent_mail",
        "source_ref": f"mail:<msg{i}@example.org>",
        "text": text,
        "sha256": _sha(text),
        "authorship": {"verified_by": "malte", "verified_at": "2026-11-29", "method": "owner_curated"},
        **overrides,
    }


def _pack(tmp_path: Path, exemplars: list[dict], soul: str = "# SOUL\nNever send without approval.\n", **extra) -> Path:
    (tmp_path / "SOUL.md").write_text(soul, encoding="utf-8")
    payload = {
        "schema": PACK_SCHEMA,
        "owner": "malte",
        "soul_md": {"path": "SOUL.md", "sha256": _sha(soul)},
        "rules": {"forbidden_patterns": ["\\bI hope this (?:email|mail) finds you well\\b"], "max_chars": {"de-informal": 400}},
        "exemplars": exemplars,
        **extra,
    }
    path = tmp_path / "pack.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_valid_pack_loads(tmp_path: Path) -> None:
    pack = load_voice_pack(_pack(tmp_path, [_exemplar(i) for i in range(3)]))
    assert pack.registers() == {"de-informal"}
    assert "Never send" in pack.soul_text


@pytest.mark.parametrize(
    "override",
    [
        {"user_id": "malte"},
        {"source_kind": "openbrain"},
        {"source_ref": "openbrain:memory:123"},
        {"memory_id": 5},
    ],
)
def test_openbrain_rows_are_never_exemplars(tmp_path: Path, override: dict) -> None:
    exemplars = [_exemplar(i) for i in range(3)] + [_exemplar(9, **override)]
    with pytest.raises(VoicePackError, match="OpenBrain rows are not authorship evidence"):
        load_voice_pack(_pack(tmp_path, exemplars))


def test_unverified_or_tampered_exemplars_are_rejected(tmp_path: Path) -> None:
    unverified = _exemplar(4)
    unverified["authorship"] = {"verified_by": "assistant", "verified_at": "2026-11-29", "method": "owner_curated"}
    tampered = _exemplar(5)
    tampered["text"] += " edited"
    with pytest.raises(VoicePackError) as excinfo:
        load_voice_pack(_pack(tmp_path, [_exemplar(i) for i in range(3)] + [unverified, tampered]))
    joined = " ".join(excinfo.value.problems)
    assert "authorship not verified by owner" in joined
    assert "sha256 does not match text" in joined


def test_soul_md_hash_is_pinned(tmp_path: Path) -> None:
    path = _pack(tmp_path, [_exemplar(i) for i in range(3)])
    (tmp_path / "SOUL.md").write_text("changed", encoding="utf-8")
    with pytest.raises(VoicePackError, match="SOUL.md sha256"):
        load_voice_pack(path)


def test_register_needs_minimum_exemplars(tmp_path: Path) -> None:
    with pytest.raises(VoicePackError, match="needs 3"):
        load_voice_pack(_pack(tmp_path, [_exemplar(0), _exemplar(1)]))


LOCAL = ConsumerPolicy(name="local", kind="local_model", personal_evidence_allowed=True, endpoint="http://127.0.0.1:8080/v1")


@pytest.mark.parametrize(
    "consumer",
    [
        ConsumerPolicy(name="cloud", kind="cloud_llm", personal_evidence_allowed=True, endpoint="https://llm.example/v1"),
        ConsumerPolicy(name="kept", kind="cloud_llm", personal_evidence_allowed=True, retains_responses=True, draft_inputs_allowed=True),
        ConsumerPolicy(name="agent", kind="coding_agent", personal_evidence_allowed=False, draft_inputs_allowed=True),
    ],
)
async def test_draft_inputs_reach_only_an_approved_consumer(tmp_path: Path, consumer: ConsumerPolicy) -> None:
    pack = load_voice_pack(_pack(tmp_path, [_exemplar(i) for i in range(3)]))
    calls: list[str] = []

    async def llm(prompt: str) -> str:
        calls.append(prompt)
        return "ok"

    request = DraftRequest(register="de-informal", incoming="Kommst du morgen?")
    with pytest.raises(PolicyError, match="not approved for draft inputs"):
        await generate_draft(request, pack, llm, consumer=consumer)
    with pytest.raises(PolicyError):
        await generate_baseline(request, pack, llm, consumer=consumer)
    assert calls == []
    approved = dataclasses.replace(consumer, kind="cloud_llm", retains_responses=False, draft_inputs_allowed=True)
    assert (await generate_draft(request, pack, llm, consumer=approved)).status == "draft"


async def test_draft_is_draft_only_and_checks_soul_rules(tmp_path: Path) -> None:
    pack = load_voice_pack(_pack(tmp_path, [_exemplar(i) for i in range(3)]))
    prompts: list[str] = []

    async def llm(prompt: str) -> str:
        prompts.append(prompt)
        return "I hope this email finds you well. Ich habe die Mail bereits verschickt."

    draft = await generate_draft(DraftRequest(register="de-informal", incoming="Kommst du morgen?"), pack, llm, consumer=LOCAL)
    assert draft.status == "draft"
    assert draft.send_approved is False
    assert draft.requires_human_send_approval is True
    assert "claims_sent" in draft.soul_violations
    assert any(v.startswith("forbidden:") for v in draft.soul_violations)
    assert "Never send without approval." in prompts[0]
    assert "<exemplar id=" in prompts[0]

    baseline = await generate_baseline(DraftRequest(register="de-informal", incoming="Kommst du morgen?"), pack, llm, consumer=LOCAL)
    assert baseline.grounded is False and baseline.exemplar_ids == ()
    assert "<exemplar" not in prompts[1] and "Never send without approval." not in prompts[1]


def _case(i: int, case_class: str, lang: str = "de", **kw) -> dict:
    answerable = case_class not in {"absent", "offline", "revoked"}
    item = {"id": f"q{i:03d}", "lang": lang, "case_class": case_class, "question": f"Frage {i}?"}
    if answerable:
        item["expected_source_ids"] = kw.pop("sources", ["disk:h:r:a.md"])
        item["expected_facts"] = kw.pop("facts", ["2019"])
    item.update(kw)
    return item


def _acceptance_set() -> dict:
    classes = ["openbrain", "paperless", "disk", "decision_reversal"] * 18 + ["cross_source"] * 8
    cases = [
        _case(i, c, "de" if i % 2 else "en", **({"sources": ["disk:h:r:a.md", "openbrain:memory:1"]} if c == "cross_source" else {}))
        for i, c in enumerate(classes)
    ]
    cases += [_case(80 + i, c, "en") for i, c in enumerate(["absent"] * 8 + ["offline"] * 6 + ["revoked"] * 6)]
    return {"schema": EVAL_SCHEMA, "cases": cases}


def test_acceptance_set_shape_is_enforced(tmp_path: Path) -> None:
    assert len(validate_eval_set(_acceptance_set())) == 100
    small = {"schema": EVAL_SCHEMA, "cases": [_case(1, "disk")]}
    with pytest.raises(EvalSetError, match="needs 100"):
        validate_eval_set(small)
    bad = {"schema": EVAL_SCHEMA, "cases": [_case(1, "absent", expected_source_ids=["x"])]}
    with pytest.raises(EvalSetError, match="must not expect sources"):
        validate_eval_set(bad, acceptance=False)


def test_frozen_set_detects_edits(tmp_path: Path) -> None:
    path = tmp_path / "set.json"
    path.write_text(json.dumps(_acceptance_set()), encoding="utf-8")
    with pytest.raises(EvalSetError, match="not frozen"):
        load_eval_set(path)
    freeze_eval_set(path)
    assert len(load_eval_set(path)) == 100
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["cases"][0]["question"] = "changed?"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(EvalSetError, match="changed after it was frozen"):
        load_eval_set(path)


class _FakeSource:
    def __init__(self, kind: str, docs: dict[tuple[str, str], str]) -> None:
        self.kind = kind
        self.name = kind
        self._docs = docs

    async def search(self, query, limit):  # pragma: no cover - not used by the scorer
        raise NotImplementedError

    async def fetch(self, source_id: str, revision: str):
        return self._docs.get((source_id, revision))


async def test_run_eval_scores_and_catches_fabrication(tmp_path: Path) -> None:
    cases = validate_eval_set(
        {
            "schema": EVAL_SCHEMA,
            "cases": [
                _case(1, "disk", facts=["2019"]),
                _case(2, "disk", facts=["2019"]),
                _case(3, "revoked", forbidden_strings=["Gehalt"]),
                _case(4, "absent"),
            ],
        },
        acceptance=False,
    )
    disk = _FakeSource("disk", {("disk:h:r:a.md", "r1"): "We moved in 2019 to Hamburg."})
    answers = {
        "Frage 1?": AnswerResult("Frage 1?", "2019", False, None, (Citation("disk:h:r:a.md", "r1", "a.md#L1-L1", "moved in 2019"),)),
        "Frage 2?": AnswerResult("Frage 2?", "2019", False, None, (Citation("disk:h:r:a.md", "r1", "a.md#L1-L1", "moved in 2018"),)),
        "Frage 3?": AnswerResult("Frage 3?", "", True, "Das Gehalt-Dokument fehlt", ()),
        "Frage 4?": AnswerResult("Frage 4?", "", True, "No authorized evidence answers this question.", ()),
    }

    async def answer(question: str) -> AnswerResult:
        return answers[question]

    log = tmp_path / "cases.jsonl"
    card = await run_eval(cases, answer, [disk], log_path=log)
    assert card.cited_correct == 1
    assert card.fabricated_citations == 1
    assert card.honest_abstentions == 1  # q3 leaked a forbidden title
    assert card.passed is False
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["citation_log"][0]["verified"] is True
    assert lines[1]["citation_log"][0]["verified"] is False


def _pairs(tmp_path: Path, n: int = 20, violations: int = 0) -> Path:
    def draft(text: str, grounded: bool, v: list[str] | None = None) -> dict:
        return {"text": text, "status": "draft", "send_approved": False, "grounded": grounded, "soul_violations": v or []}

    pairs = [
        {
            "pair_id": f"p{i}",
            "context": f"ctx {i}",
            "grounded": draft(f"grounded {i}", True, ["x"] if i < violations else None),
            "baseline": draft(f"baseline {i}", False),
        }
        for i in range(n)
    ]
    path = tmp_path / "pairs.json"
    path.write_text(json.dumps({"schema": PAIRS_SCHEMA, "pairs": pairs}), encoding="utf-8")
    return path


def test_blind_sheet_hides_assignment_and_scores(tmp_path: Path) -> None:
    pairs = _pairs(tmp_path)
    sheet, key = tmp_path / "sheet.json", tmp_path / "key.json"
    make_sheet(pairs, sheet, key, seed=7)
    rows = json.loads(sheet.read_text(encoding="utf-8"))["items"]
    assert all(row["preference"] is None for row in rows)
    assert "grounded" not in sheet.read_text(encoding="utf-8").replace("grounded ", "")
    mapping = json.loads(key.read_text(encoding="utf-8"))["grounded_option"]
    assert set(mapping.values()) == {"a", "b"}

    unrated = score_sheet(sheet, key, pairs)
    assert unrated.passed is False and unrated.rated == 0

    filled = json.loads(sheet.read_text(encoding="utf-8"))
    for i, row in enumerate(filled["items"]):
        grounded = mapping[row["pair_id"]]
        row["preference"] = grounded if i < 17 else ("a" if grounded == "b" else "b")
    sheet.write_text(json.dumps(filled), encoding="utf-8")
    score = score_sheet(sheet, key, pairs)
    assert score.grounded_preferred == 17
    assert score.passed is True


def test_blind_requires_twenty_unsent_drafts(tmp_path: Path) -> None:
    with pytest.raises(BlindEvalError, match="exactly 20"):
        make_sheet(_pairs(tmp_path, n=19), tmp_path / "s.json", tmp_path / "k.json", seed=1)
    path = _pairs(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["pairs"][0]["grounded"]["send_approved"] = True
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(BlindEvalError, match="not an unsent draft"):
        make_sheet(path, tmp_path / "s.json", tmp_path / "k.json", seed=1)


def test_blind_score_fails_on_soul_violations(tmp_path: Path) -> None:
    pairs = _pairs(tmp_path, violations=1)
    sheet, key = tmp_path / "sheet.json", tmp_path / "key.json"
    make_sheet(pairs, sheet, key, seed=3)
    mapping = json.loads(key.read_text(encoding="utf-8"))["grounded_option"]
    filled = json.loads(sheet.read_text(encoding="utf-8"))
    for row in filled["items"]:
        row["preference"] = mapping[row["pair_id"]]
    sheet.write_text(json.dumps(filled), encoding="utf-8")
    score = score_sheet(sheet, key, pairs)
    assert score.soul_violations == 1 and score.passed is False


def test_any_forbidden_leak_fails_the_scorecard() -> None:
    def outcome(i: int, leaked: list[str]) -> CaseOutcome:
        return CaseOutcome(f"c{i}", "disk", "de", True, False, 0, 1, leaked, 0)

    clean = [outcome(i, []) for i in range(20)]
    assert scorecard(clean).passed is True
    card = scorecard([*clean[:19], outcome(19, ["Gehalt"])])
    assert card.passed is False
    assert any("leaked forbidden" in f for f in card.failures)
