"""Source fetch/verification paths and end-to-end CLI runs with a fake model."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from open_brain.personal_plane import cli as plane_cli
from open_brain.personal_plane.authz import revoke_source, verify_revocation
from open_brain.personal_plane.sources import OpenBrainEvidenceSource, PaperlessEvidenceSource, paperless_revision
from open_brain.personal_plane.state import PlaneState

from .test_boundary_and_cli import _write_plane
from .test_voice_and_eval import _acceptance_set, _exemplar, _pack

DOC = {"id": 3, "title": "Steuerbescheid 2023", "content": "Steuerbescheid 2023: Erstattung 412 EUR.", "modified": "2024-05-01T00:00:00Z"}


def _paperless(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_paperless_fetch_uses_recorded_snapshot_after_source_changes(tmp_path: Path) -> None:
    state = PlaneState(tmp_path / "s.sqlite3")
    current = dict(DOC)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/documents/":
            return httpx.Response(200, json={"results": [current]})
        return httpx.Response(200, json=current)

    async with _paperless(handler) as client:
        source = PaperlessEvidenceSource("https://p.example", "t", http_client=client, state=state)
        result = await source.search("Erstattung", 5)
        item = result.items[0]
        assert item.source_id == "paperless:p.example:3"
        current["content"] = "Steuerbescheid 2023: Erstattung korrigiert auf 400 EUR."
        current["modified"] = "2024-06-01T00:00:00Z"
        # The old revision stays verifiable from the snapshot taken at adoption.
        assert await source.fetch(item.source_id, item.revision) == DOC["content"]
        live_revision = paperless_revision(current, current["content"])
        assert await source.fetch(item.source_id, live_revision) == current["content"]
        assert await source.fetch(item.source_id, "modified=x;sha256=y") is None

    report = revoke_source(item.source_id, state=state, reason="owner")
    assert report.flushed_snapshots == 1
    assert verify_revocation(item.source_id, state=state).ok
    assert state.snapshot(item.source_id, item.revision) is None
    async with _paperless(handler) as client:
        source = PaperlessEvidenceSource("https://p.example", "t", http_client=client, state=state)
        assert await source.fetch(item.source_id, live_revision) is None  # no live OCR for a revoked id


async def test_paperless_status_mapping(tmp_path: Path) -> None:
    async with _paperless(lambda r: httpx.Response(401)) as client:
        result = await PaperlessEvidenceSource("https://p", "t", http_client=client).search("x", 5)
    assert result.status.status == "error" and result.status.detail == "HTTP 401"
    unconfigured = await PaperlessEvidenceSource(None, None).search("x", 5)
    assert unconfigured.status.status == "not_configured"


def test_openbrain_search_requires_confirmed_read_only_mode() -> None:
    import pytest

    from open_brain.personal_plane.sources import OpenBrainSideEffectError, read_only_results

    with pytest.raises(OpenBrainSideEffectError):
        read_only_results({"total": 1, "results": [{"id": 1}]})  # a server without the switches
    with pytest.raises(OpenBrainSideEffectError):
        read_only_results({"results": [], "side_effects": {"rerank": True, "track_retrieval": False}})
    ok = {"results": [{"id": 1}], "side_effects": {"rerank": False, "track_retrieval": False}}
    assert read_only_results(ok) == [{"id": 1}]


async def test_openbrain_mcp_search_sends_read_only_flags(monkeypatch) -> None:
    import open_brain.cli.client as client

    calls: list[tuple[str, dict]] = []

    async def call_tool(name: str, args: dict):
        calls.append((name, args))
        return json.dumps({"total": 1, "results": [{"id": 3, "content": "fact", "updated_at": "u"}]})

    monkeypatch.setattr(client, "call_tool", call_tool)
    source = OpenBrainEvidenceSource.from_mcp_client()
    result = await source.search("q", 2)
    assert calls[0] == ("search", {"query": "q", "limit": 2, "rerank": False, "track_retrieval": False})
    assert result.items == () and result.status.status == "error"  # unconfirmed: nothing released


async def test_openbrain_fetch_checks_revision() -> None:
    async def search(query: str, limit: int):
        raise httpx.ConnectError("down")

    async def fetch(ids):
        return [{"id": ids[0], "content": "fact", "updated_at": "2025-01-01"}]

    source = OpenBrainEvidenceSource(search=search, fetch=fetch)
    assert (await source.search("q", 3)).status.status == "offline"
    assert await source.fetch("openbrain:memory:9", "2025-01-01") == "fact"
    assert await source.fetch("openbrain:memory:9", "2024-01-01") is None
    revoked = OpenBrainEvidenceSource(search=search, fetch=fetch, revoked=lambda sid: sid == "openbrain:memory:9")
    assert await revoked.fetch("openbrain:memory:9", "2025-01-01") is None
    assert await source.fetch("disk:x", "r") is None


def _fake_llm(responses):
    async def call(prompt: str) -> str:
        return responses(prompt)

    return call


def test_cli_ask_and_eval_run_with_fake_model(tmp_path: Path, capsys, monkeypatch) -> None:
    root = tmp_path / "notes"
    root.mkdir()
    (root / "a.md").write_text("Der Umzug nach Hamburg war 2019.\n", encoding="utf-8")
    config = _write_plane(tmp_path, root)
    config.write_text(config.read_text(encoding="utf-8") + '\n[llm]\nbase_url = "http://llm.invalid/v1"\nmodel = "m"\n', encoding="utf-8")

    def respond(prompt: str) -> str:
        if 'source_id="disk:solaris:notes:a.md"' in prompt:
            return json.dumps({"abstained": False, "answer": "2019", "citations": [{"source_id": "disk:solaris:notes:a.md", "quote": "Umzug nach Hamburg war 2019"}]})
        return json.dumps({"abstained": True, "gap": "nothing", "answer": "", "citations": []})

    monkeypatch.setattr(plane_cli, "make_llm", lambda _config: _fake_llm(respond))
    assert plane_cli.main(["--config", str(config), "index"]) == 0
    capsys.readouterr()
    assert plane_cli.main(["--config", str(config), "ask", "Wann war der Umzug nach Hamburg?"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["abstained"] is False
    assert answer["citations"][0]["source_id"] == "disk:solaris:notes:a.md"

    raw = _acceptance_set()
    for case in raw["cases"]:
        if case["case_class"] not in {"absent", "offline", "revoked"}:
            case["question"] = f"{case['id']} Umzug Hamburg?"
            case["expected_source_ids"] = ["disk:solaris:notes:a.md"]
            if case["case_class"] == "cross_source":
                case["expected_source_ids"] = ["disk:solaris:notes:a.md", "paperless:p:1"]
        else:
            case["question"] = f"{case['id']} Quantenphysik Vorlesung?"
    set_path = tmp_path / "eval.json"
    set_path.write_text(json.dumps(raw), encoding="utf-8")
    assert plane_cli.main(["eval", "freeze", str(set_path)]) == 0
    capsys.readouterr()
    out = tmp_path / "run"
    assert plane_cli.main(["--config", str(config), "eval", "run", str(set_path), "--out", str(out)]) == 0
    card = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert card["answerable"] == 80 and card["unanswerable"] == 20
    assert card["honest_abstentions"] == 20
    assert card["fabricated_citations"] == 0
    assert card["cited_correct"] == 72  # the 8 cross_source cases need a second source
    assert card["passed"] is True  # 72/80 meets the 90 % floor
    assert len((out / "cases.jsonl").read_text(encoding="utf-8").splitlines()) == 100
    capsys.readouterr()


def test_cli_voice_validate_and_draft(tmp_path: Path, capsys, monkeypatch) -> None:
    root = tmp_path / "notes"
    root.mkdir()
    config = _write_plane(tmp_path, root)
    config.write_text(config.read_text(encoding="utf-8") + '\n[llm]\nbase_url = "http://llm.invalid/v1"\nmodel = "m"\n', encoding="utf-8")
    pack = _pack(tmp_path, [_exemplar(i) for i in range(3)])
    incoming = tmp_path / "in.txt"
    incoming.write_text("Kommst du morgen?", encoding="utf-8")
    monkeypatch.setattr(plane_cli, "make_llm", lambda _config: _fake_llm(lambda _p: "Klar, bis morgen!\n\nMalte"))

    assert plane_cli.main(["voice", "validate", str(pack)]) == 0
    assert json.loads(capsys.readouterr().out)["registers"] == {"de-informal": 3}
    draft_args = ["--config", str(config), "draft", "--pack", str(pack), "--register", "de-informal", "--incoming", str(incoming)]
    assert plane_cli.main(draft_args) == 2  # the answer consumer is not approved for draft inputs
    assert "not approved for draft inputs" in capsys.readouterr().err

    def no_retrieval(*args, **kwargs):
        raise AssertionError("evidence query sent before the draft gate")

    monkeypatch.setattr(plane_cli, "federated_retrieve", no_retrieval)
    assert plane_cli.main([*draft_args, "--evidence-query", "Umzug"]) == 2
    assert "not approved for draft inputs" in capsys.readouterr().err
    monkeypatch.undo()
    monkeypatch.setattr(plane_cli, "make_llm", lambda _config: _fake_llm(lambda _p: "Klar, bis morgen!\n\nMalte"))
    config.write_text(
        config.read_text(encoding="utf-8").replace('endpoint = "http://llm.invalid/v1"\n', 'endpoint = "http://llm.invalid/v1"\ndraft_inputs_allowed = true\n'),
        encoding="utf-8",
    )
    assert plane_cli.main(draft_args) == 0
    draft = json.loads(capsys.readouterr().out)
    assert draft["status"] == "draft" and draft["send_approved"] is False

    broken = json.loads(pack.read_text(encoding="utf-8"))
    broken["exemplars"].append(_exemplar(7, user_id="malte"))
    pack.write_text(json.dumps(broken), encoding="utf-8")
    assert plane_cli.main(["voice", "validate", str(pack)]) == 2
    assert "OpenBrain rows" in capsys.readouterr().err
