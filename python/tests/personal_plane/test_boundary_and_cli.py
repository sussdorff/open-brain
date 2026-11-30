"""Trust boundary, egress and CLI checks for the personal plane."""

from __future__ import annotations

import ast
import json
import socket
from pathlib import Path

import httpx
import pytest

import open_brain.personal_plane as personal_plane
from open_brain.personal_plane.cli import main
from open_brain.personal_plane.plane import LlmConfig, load_plane_config, make_llm

PACKAGE_DIR = Path(personal_plane.__file__).parent
SRC_DIR = PACKAGE_DIR.parent
FORBIDDEN_IMPORTS = (
    "open_brain.server",
    "open_brain.data_layer.embedding",
    "open_brain.data_layer.reranker",
    "open_brain.data_layer.postgres",
    "voyageai",
    "smtplib",
    "imaplib",
)


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_plane_imports_no_embedding_server_or_mail_send_code() -> None:
    for module in PACKAGE_DIR.glob("*.py"):
        bad = {name for name in _imports(module) if name.startswith(FORBIDDEN_IMPORTS)}
        assert not bad, f"{module.name} imports {bad}"


def test_mcp_server_and_ob_cli_do_not_reach_the_plane() -> None:
    """Personal sources stay out of the coding-agent-reachable OpenBrain MCP."""
    reachable = [SRC_DIR / "server.py", *(SRC_DIR / "cli").glob("*.py"), *(SRC_DIR / "data_layer").glob("*.py")]
    for module in reachable:
        assert not any(name.startswith("open_brain.personal_plane") for name in _imports(module)), module


def test_mcp_tool_names_expose_no_personal_source() -> None:
    import open_brain.server as server

    names = {tool.name for tool in server.mcp._tool_manager.list_tools()}
    assert names, "server registers tools"
    assert not {n for n in names if any(word in n for word in ("personal", "disk", "voice", "draft", "fastmail", "moneymoney"))}


def test_plane_has_no_send_path() -> None:
    for module in PACKAGE_DIR.glob("*.py"):
        text = module.read_text(encoding="utf-8")
        for needle in ("send_email", "sendmail", "emailsubmission", "smtp"):
            assert needle not in text.lower(), (module.name, needle)


def _write_plane(tmp_path: Path, root: Path) -> Path:
    config = tmp_path / "plane.toml"
    config.write_text(
        f'''
state_path = "{tmp_path / 'state' / 'plane.sqlite3'}"
answer_consumer = "cloud-llm"

[disk]
index_path = "{tmp_path / 'state' / 'disk.sqlite3'}"
host = "solaris"

[[disk.roots]]
id = "notes"
path = "{root}"

[[consumers]]
name = "cloud-llm"
kind = "cloud_llm"
personal_evidence_allowed = true
retains_responses = false
endpoint = "http://llm.invalid/v1"

[[consumers]]
name = "honcho"
kind = "memory_sink"
personal_evidence_allowed = true
retains_responses = true
''',
        encoding="utf-8",
    )
    return config


def test_cli_index_ledger_search_revoke_offline(tmp_path: Path, capsys, monkeypatch) -> None:
    def deny(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    root = tmp_path / "notes"
    root.mkdir()
    (root / "a.md").write_text("Der Umzug nach Hamburg war 2019.\n", encoding="utf-8")
    (root / ".env").write_text("X=1", encoding="utf-8")
    config = str(_write_plane(tmp_path, root))

    assert main(["--config", config, "index"]) == 0
    ledger = json.loads(capsys.readouterr().out)
    assert ledger["closed"] is True
    assert ledger["roots"][0]["unknown"] == 0
    assert ledger["roots"][0]["excluded_by_reason"] == {"hard_deny:.env*": 1}

    assert main(["--config", config, "search", "Umzug Hamburg"]) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["items"][0]["source_id"] == "disk:solaris:notes:a.md"

    assert main(["--config", config, "search", "Umzug", "--consumer", "honcho"]) == 0
    assert json.loads(capsys.readouterr().out)["items"] == []

    assert main(["--config", config, "revoke", "disk:solaris:notes:a.md", "--reason", "test"]) == 0
    revoked = json.loads(capsys.readouterr().out)
    assert revoked["verification"]["ok"] is True
    assert main(["--config", config, "search", "Umzug"]) == 0
    assert json.loads(capsys.readouterr().out)["items"] == []

    assert main(["--config", config, "index"]) == 0
    after = json.loads(capsys.readouterr().out)["roots"][0]
    assert after["excluded_by_reason"]["revoked"] == 1

    root.rename(tmp_path / "away")
    assert main(["--config", config, "ledger"]) == 0
    offline = json.loads(capsys.readouterr().out)["roots"][0]
    assert offline["source_offline"] is True  # checked when the ledger is reported, not only at index time
    assert main(["--config", config, "index"]) == 0
    offline = json.loads(capsys.readouterr().out)["roots"][0]
    assert offline["source_offline"] is True
    assert offline["snapshot_age_seconds"] is not None


def test_cli_reports_config_errors(tmp_path: Path, capsys) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text('answer_consumer = "nobody"\n', encoding="utf-8")
    assert main(["--config", str(bad), "ledger"]) == 2
    assert "answer_consumer" in capsys.readouterr().err


def test_plane_config_rejects_unknown_consumer_kind(tmp_path: Path) -> None:
    from open_brain.personal_plane.config import ConfigError

    path = tmp_path / "p.toml"
    path.write_text('answer_consumer = "x"\n[[consumers]]\nname = "x"\nkind = "smtp"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown consumer kind"):
        load_plane_config(path)


_CONSUMER = 'answer_consumer = "c"\n[[consumers]]\nname = "c"\nkind = "cloud_llm"\npersonal_evidence_allowed = true\n'


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (_CONSUMER + 'endpoint = "https://llm.example/v1"\n', "must declare retains_responses explicitly"),
        (_CONSUMER + "retains_responses = false\n", "must declare the endpoint"),
        (
            _CONSUMER + 'retains_responses = false\nendpoint = "https://llm.example/v1"\n[llm]\nbase_url = "https://other.example/v1"\nmodel = "m"\n',
            "is not the endpoint",
        ),
        (
            _CONSUMER + 'retains_responses = false\nendpoint = "https://openrouter.ai/api/v1"\n[llm]\nbase_url = "https://openrouter.ai/api/v1"\nmodel = "m"\n',
            "openrouter_data_collection",
        ),
        (
            _CONSUMER + 'retains_responses = false\nendpoint = "https://llm.example/v1"\n[openbrain]\nenabled = true\n',
            "query_egress_acknowledged",
        ),
        (
            _CONSUMER + 'retains_responses = false\nendpoint = "https://llm.example/v1"\ndraft_inputs_allowed = "false"\n',
            "draft_inputs_allowed must be true or false",
        ),
        (
            _CONSUMER + 'retains_responses = "no"\nendpoint = "https://llm.example/v1"\n',
            "retains_responses must be true or false",
        ),
    ],
)
def test_plane_config_requires_explicit_bound_consumer_declarations(tmp_path: Path, body: str, error: str) -> None:
    from open_brain.personal_plane.config import ConfigError

    path = tmp_path / "p.toml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError, match=error):
        load_plane_config(path)


def test_plane_config_accepts_acknowledged_openbrain_and_bound_llm(tmp_path: Path) -> None:
    path = tmp_path / "p.toml"
    path.write_text(
        _CONSUMER
        + 'retains_responses = false\nendpoint = "https://openrouter.ai/api/v1/"\n'
        + '[llm]\nbase_url = "https://openrouter.ai/api/v1"\nmodel = "m"\nopenrouter_data_collection = "deny"\n'
        + "[openbrain]\nenabled = true\nquery_egress_acknowledged = true\n",
        encoding="utf-8",
    )
    config = load_plane_config(path)
    assert config.openbrain_enabled is True
    assert config.consumer().endpoint == "https://openrouter.ai/api/v1"


async def test_llm_client_requests_zero_retention_routing(monkeypatch) -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        assert request.headers["Authorization"] == "Bearer k"
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setenv("PLANE_TEST_KEY", "k")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        call = make_llm(
            LlmConfig(base_url="https://llm.example/v1", model="m", api_key_env="PLANE_TEST_KEY", openrouter_data_collection="deny"),
            http_client=client,
        )
        assert await call("hi") == "ok"
    assert seen[0]["provider"] == {"data_collection": "deny"}
    assert seen[0]["messages"] == [{"role": "user", "content": "hi"}]
