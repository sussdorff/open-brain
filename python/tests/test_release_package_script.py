"""The repository script cognovis-release runs to build and upload open-brain.

cognovis/cognovis-platform#208, script contract version 1: cognovis-release
executes `scripts/release/package.py build|publish` from the frozen worktree
root. These tests drive the script's entry point with an injected command
runner, so they observe the commands it would run without building or
uploading anything.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "release" / "package.py"


def load_script():
    spec = importlib.util.spec_from_file_location("release_package_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclasses resolve their module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeRunner:
    """Records every command; `uv build` leaves what the real one leaves."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str] | None]] = []
        self.version: str | None = None
        self.extra_wheels: list[str] = []
        #: The version the build actually produces, as a stale version file would.
        self.built_version: str | None = None

    def __call__(
        self, argv: Sequence[str], env: Mapping[str, str] | None = None
    ) -> str:
        argv = list(argv)
        self.calls.append((argv, None if env is None else dict(env)))
        if argv[:2] == ["uv", "version"]:
            self.version = argv[2]
        if argv[:2] == ["uv", "build"]:
            out = Path(argv[argv.index("--out-dir") + 1])
            out.mkdir(parents=True, exist_ok=True)
            # uv build drops a .gitignore into its output directory.
            (out / ".gitignore").write_text("*")
            version = self.built_version or self.version
            self._wheel(out / f"open_brain-{version}-py3-none-any.whl")
            for name in self.extra_wheels:
                self._wheel(out / name)
        return ""

    def _wheel(self, path: Path) -> None:
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("placeholder.txt", "")

    def commands(self) -> list[list[str]]:
        return [argv for argv, _ in self.calls]


def build_args(distribution: str, version: str, out: Path) -> list[str]:
    return [
        "build",
        "--distribution",
        distribution,
        "--version",
        version,
        "--out",
        str(out),
    ]


class FakeIndex:
    """A simple index serving the given files per normalized project name."""

    def __init__(self, files: Mapping[str, Sequence[str]] | None = None) -> None:
        self.files = dict(files or {})
        self.requests: list[tuple[str, str, str]] = []

    def __call__(self, url: str, username: str, password: str) -> str | None:
        self.requests.append((url, username, password))
        project = url.rstrip("/").rsplit("/", 1)[-1]
        if project not in self.files:
            return None
        anchors = "\n".join(
            f'<a href="/api/packages/cognovis/pypi/files/{project}/x/{name}'
            f'#sha256={"0" * 64}">{name}</a>'
            for name in self.files[project]
        )
        return f"<!DOCTYPE html><html><body>{anchors}</body></html>"


def write_project(tmp_path: Path, dependencies: Sequence[str] = ()) -> Path:
    """A worktree root whose python/pyproject.toml lists `dependencies`."""
    root = tmp_path / "worktree"
    manifest = root / "python" / "pyproject.toml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    listed = ", ".join(f'"{item}"' for item in dependencies)
    manifest.write_text(
        f'[project]\nname = "open-brain"\nversion = "0.34.0"\n'
        f"dependencies = [{listed}]\n",
        encoding="utf-8",
    )
    return root


def unpinned(tmp_path: Path) -> dict[str, object]:
    """Entry-point overrides for a project without a Cognovis pin."""
    return {"root": write_project(tmp_path), "read_index": FakeIndex()}


READ_INDEX_URL = "https://index.invalid/api/packages/cognovis/pypi"
READ_USERNAME = "index-reader"
READ_PASSWORD = "index-read-secret"


@pytest.fixture
def read_environment(monkeypatch):
    monkeypatch.setenv("COGNOVIS_PACKAGE_INDEX_URL", READ_INDEX_URL)
    monkeypatch.setenv("UV_INDEX_COGNOVIS_USERNAME", READ_USERNAME)
    monkeypatch.setenv("UV_INDEX_COGNOVIS_PASSWORD", READ_PASSWORD)


def test_an_unpublished_cognovis_pin_refuses_the_build_before_any_command(
    tmp_path, read_environment, capsys
):
    script = load_script()
    root = write_project(
        tmp_path, ["cognovis-cli-provenance==2026.10.0", "pyyaml>=6.0.0"]
    )
    runner = FakeRunner()
    index = FakeIndex(
        {
            "cognovis-cli-provenance": [
                "cognovis_cli_provenance-2026.8.23-py3-none-any.whl",
                "cognovis_cli_provenance-2026.9.0.tar.gz",
            ]
        }
    )
    out = tmp_path / "out"

    code = script.main(
        build_args("open-brain", "2026.10.0", out),
        run=runner,
        read_index=index,
        root=root,
    )

    assert code != 0
    assert runner.calls == []
    assert not out.exists()
    error = capsys.readouterr().err
    assert "cognovis-cli-provenance==2026.10.0" in error
    assert READ_PASSWORD not in error
    assert index.requests == [
        (
            f"{READ_INDEX_URL}/simple/cognovis-cli-provenance/",
            READ_USERNAME,
            READ_PASSWORD,
        )
    ]


def test_a_cognovis_package_the_index_does_not_know_is_unpublished(
    tmp_path, read_environment, capsys
):
    script = load_script()
    root = write_project(tmp_path, ["cognovis-common==2026.10.5"])
    runner = FakeRunner()

    code = script.main(
        build_args("open-brain", "2026.10.0", tmp_path / "out"),
        run=runner,
        read_index=FakeIndex(),
        root=root,
    )

    assert code != 0
    assert runner.calls == []
    assert "cognovis-common==2026.10.5" in capsys.readouterr().err


def test_every_published_cognovis_pin_lets_the_build_run(tmp_path, read_environment):
    script = load_script()
    root = write_project(
        tmp_path,
        [
            "cognovis_cli_provenance == 2026.8.23",
            # Not a Cognovis package, and not an exact pin: neither is looked up.
            "shtab==1.11.0",
            "cognovis-common>=2026.10.3",
        ],
    )
    runner = FakeRunner()
    index = FakeIndex(
        {
            "cognovis-cli-provenance": [
                "cognovis_cli_provenance-2026.8.23-py3-none-any.whl"
            ]
        }
    )
    out = tmp_path / "out"

    code = script.main(
        build_args("open-brain", "2026.10.0", out),
        run=runner,
        read_index=index,
        root=root,
    )

    assert code == 0
    assert [url for url, _, _ in index.requests] == [
        f"{READ_INDEX_URL}/simple/cognovis-cli-provenance/"
    ]
    assert [item.name for item in out.iterdir()] == [
        "open_brain-2026.10.0-py3-none-any.whl"
    ]


def test_a_pin_matches_a_published_version_however_either_is_padded(
    tmp_path, read_environment
):
    script = load_script()
    root = write_project(tmp_path, ["cognovis-cli-provenance==2027.01.0"])
    index = FakeIndex(
        {"cognovis-cli-provenance": ["cognovis_cli_provenance-2027.1.0.tar.gz"]}
    )

    code = script.main(
        build_args("open-brain", "2027.1.3", tmp_path / "out"),
        run=FakeRunner(),
        read_index=index,
        root=root,
    )

    assert code == 0


def test_without_a_cognovis_pin_the_build_reads_no_index(tmp_path, monkeypatch):
    script = load_script()
    monkeypatch.delenv("UV_INDEX_COGNOVIS_USERNAME", raising=False)
    monkeypatch.delenv("UV_INDEX_COGNOVIS_PASSWORD", raising=False)
    root = write_project(tmp_path, ["fastapi>=0.115.0"])
    index = FakeIndex()

    code = script.main(
        build_args("open-brain", "2026.10.0", tmp_path / "out"),
        run=FakeRunner(),
        read_index=index,
        root=root,
    )

    assert code == 0
    assert index.requests == []


def test_a_cognovis_pin_without_index_read_credentials_is_refused(
    tmp_path, read_environment, monkeypatch, capsys
):
    script = load_script()
    monkeypatch.delenv("UV_INDEX_COGNOVIS_PASSWORD")
    root = write_project(tmp_path, ["cognovis-cli-provenance==2026.8.23"])
    runner = FakeRunner()
    index = FakeIndex()

    code = script.main(
        build_args("open-brain", "2026.10.0", tmp_path / "out"),
        run=runner,
        read_index=index,
        root=root,
    )

    assert code != 0
    assert runner.calls == [] and index.requests == []
    assert "UV_INDEX_COGNOVIS_PASSWORD" in capsys.readouterr().err


def test_the_index_defaults_to_the_cognovis_forgejo_index(
    tmp_path, read_environment, monkeypatch
):
    script = load_script()
    monkeypatch.delenv("COGNOVIS_PACKAGE_INDEX_URL")
    root = write_project(tmp_path, ["cognovis-cli-provenance==2026.8.23"])
    index = FakeIndex()

    script.main(
        build_args("open-brain", "2026.10.0", tmp_path / "out"),
        run=FakeRunner(),
        read_index=index,
        root=root,
    )

    assert index.requests[0][0] == (
        "https://git.cognovis.de/api/packages/cognovis/pypi/simple/"
        "cognovis-cli-provenance/"
    )


def test_the_repository_pins_are_the_ones_the_check_reads():
    """The committed project pins cognovis-cli-provenance exactly."""
    script = load_script()

    pins = script.exact_cognovis_pins(REPO_ROOT)

    assert [name for name, _ in pins] == ["cognovis-cli-provenance"]


def test_build_stamps_the_python_project_and_leaves_only_its_wheel(tmp_path):
    script = load_script()
    runner = FakeRunner()
    out = tmp_path / "out"
    out.mkdir()

    code = script.main(
        build_args("open-brain", "2026.10.5", out), run=runner, **unpinned(tmp_path)
    )

    assert code == 0
    commands = runner.commands()
    assert commands[0] == [
        "uv",
        "version",
        "2026.10.5",
        "--frozen",
        "--project",
        "python",
    ]
    build = commands[1]
    assert build[:4] == ["uv", "build", "python", "--wheel"]
    assert build[4] == "--out-dir"
    assert Path(build[5]) != out
    assert len(commands) == 2
    assert sorted(path.name for path in out.iterdir()) == [
        "open_brain-2026.10.5-py3-none-any.whl"
    ]


INDEX_URL = "https://index.invalid/api/packages/cognovis/pypi"
USERNAME = "release-bot"
TOKEN = "s3cret-token-value"


def publish_args(distribution: str, version: str, dist: Path) -> list[str]:
    return [
        "publish",
        "--distribution",
        distribution,
        "--version",
        version,
        "--dist",
        str(dist),
    ]


@pytest.fixture
def index_environment(monkeypatch):
    monkeypatch.setenv("COGNOVIS_PACKAGE_INDEX_URL", INDEX_URL)
    monkeypatch.setenv("COGNOVIS_PACKAGE_INDEX_USERNAME", USERNAME)
    monkeypatch.setenv("COGNOVIS_PACKAGE_INDEX_TOKEN", TOKEN)


def test_publish_uploads_every_file_with_credentials_only_in_the_environment(
    tmp_path, index_environment, capsys
):
    script = load_script()
    runner = FakeRunner()
    dist = tmp_path / "dist"
    dist.mkdir()
    wheel = dist / "open_brain-2026.10.0-py3-none-any.whl"
    sdist = dist / "open_brain-2026.10.0.tar.gz"
    wheel.write_bytes(b"wheel")
    sdist.write_bytes(b"sdist")

    code = script.main(publish_args("open-brain", "2026.10.0", dist), run=runner)

    assert code == 0
    [(argv, env)] = runner.calls
    assert argv == [
        "uvx",
        "twine",
        "upload",
        "--non-interactive",
        "--disable-progress-bar",
        "--repository-url",
        INDEX_URL,
        str(wheel),
        str(sdist),
    ]
    assert env is not None
    assert env["TWINE_USERNAME"] == USERNAME
    assert env["TWINE_PASSWORD"] == TOKEN
    assert all(TOKEN not in part for part in argv)
    output = capsys.readouterr()
    assert TOKEN not in output.out + output.err


@pytest.mark.parametrize(
    "missing",
    [
        "COGNOVIS_PACKAGE_INDEX_URL",
        "COGNOVIS_PACKAGE_INDEX_USERNAME",
        "COGNOVIS_PACKAGE_INDEX_TOKEN",
    ],
)
def test_publish_without_an_index_variable_uploads_nothing(
    tmp_path, index_environment, monkeypatch, capsys, missing
):
    script = load_script()
    runner = FakeRunner()
    monkeypatch.delenv(missing)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "open_brain-2026.10.0-py3-none-any.whl").write_bytes(b"wheel")

    code = script.main(publish_args("open-brain", "2026.10.0", dist), run=runner)

    assert code != 0
    assert runner.calls == []
    output = capsys.readouterr()
    assert missing in output.err
    assert TOKEN not in output.out + output.err


def test_publish_of_an_empty_directory_uploads_nothing(
    tmp_path, index_environment, capsys
):
    script = load_script()
    runner = FakeRunner()
    dist = tmp_path / "dist"
    dist.mkdir()

    code = script.main(publish_args("open-brain", "2026.10.0", dist), run=runner)

    assert code != 0
    assert runner.calls == []
    assert "no distribution file" in capsys.readouterr().err


def test_the_repository_declares_the_package_cognovis_release_admits():
    import tomllib

    declaration = tomllib.loads(
        (REPO_ROOT / ".cognovis" / "repo.toml").read_text(encoding="utf-8")
    )
    [entry] = declaration["release"]["package"]

    # The product, distribution and tag series cognovis-release's spec admits.
    assert entry["product"] == "open-brain"
    assert entry["distribution"] == "open-brain"
    assert entry["tag_prefix"] == ""
    assert entry["script"] == "scripts/release/package.py"
    # The wheel is built from python/ alone (pyproject.toml, src/, and the
    # .gitignore hatchling honours); tests, operator scripts and the lock
    # never reach it.
    assert entry["path"] == "python/"
    assert entry["exclude"] == ["python/tests/", "python/scripts/", "python/uv.lock"]
    # cognovis-release runs no gate of its own, so landing waits for CI.
    assert declaration["landing"]["wait_for_ci"] is True


def test_cognovis_release_is_the_only_route_that_publishes_the_package():
    """open-brain released through cognovis-release (2026.10.0), so the old
    tag workflow and its changelog config are removed and no Forgejo workflow
    uploads to the package index (cognovis/cognovis-platform#208)."""
    workflows = REPO_ROOT / ".forgejo" / "workflows"

    assert not (workflows / "release.yml").exists()
    assert not (REPO_ROOT / "cliff.toml").exists()
    for workflow in sorted(workflows.glob("*.y*ml")):
        body = workflow.read_text(encoding="utf-8")
        assert "twine" not in body, workflow.name
        assert "api/packages/cognovis/pypi" not in body, workflow.name


def test_an_unknown_distribution_is_refused_before_any_command(tmp_path, capsys):
    script = load_script()
    runner = FakeRunner()

    code = script.main(build_args("open-brain-cli", "2026.10.1", tmp_path), run=runner)

    assert code != 0
    assert runner.calls == []
    error = capsys.readouterr().err
    assert "open-brain-cli" in error
    assert "this repository builds open-brain" in error


def test_a_build_yielding_a_second_wheel_is_refused(tmp_path, capsys):
    script = load_script()
    runner = FakeRunner()
    runner.extra_wheels = ["open_brain-2026.10.6-py3-none-win_amd64.whl"]
    out = tmp_path / "out"

    code = script.main(
        build_args("open-brain", "2026.10.6", out), run=runner, **unpinned(tmp_path)
    )

    assert code != 0
    assert "exactly one" in capsys.readouterr().err
    assert not out.exists() or list(out.iterdir()) == []


def test_a_wheel_at_another_version_is_refused(tmp_path, capsys):
    """A stamp that did not take effect leaves the committed 0.34.0 wheel."""
    script = load_script()
    runner = FakeRunner()
    runner.built_version = "0.34.0"
    out = tmp_path / "out"

    code = script.main(
        build_args("open-brain", "2026.10.6", out), run=runner, **unpinned(tmp_path)
    )

    assert code != 0
    assert "open_brain-0.34.0-py3-none-any.whl" in capsys.readouterr().err
    assert not out.exists() or list(out.iterdir()) == []


def test_a_zero_padded_calendar_version_is_stamped_and_built_normalized(tmp_path):
    """PEP 440 drops the month's leading zero from the wheel name and METADATA."""
    script = load_script()
    runner = FakeRunner()
    out = tmp_path / "out"

    code = script.main(
        build_args("open-brain", "2027.01.1", out), run=runner, **unpinned(tmp_path)
    )

    assert code == 0
    stamp = runner.commands()[0]
    assert stamp[:3] == ["uv", "version", "2027.1.1"]
    assert not any("2027.01.1" in argv for argv in runner.commands())
    assert [item.name for item in out.iterdir()] == [
        "open_brain-2027.1.1-py3-none-any.whl"
    ]


def test_a_failing_command_fails_the_step(tmp_path, capsys):
    script = load_script()

    def failing(argv, env=None):
        raise script.PackageScriptError(f"{argv[0]} {argv[1]} failed with exit 2")

    code = script.main(
        build_args("open-brain", "2026.10.6", tmp_path),
        run=failing,
        **unpinned(tmp_path),
    )

    assert code != 0
    assert "uv version failed" in capsys.readouterr().err


def test_the_command_runner_turns_a_non_zero_exit_into_an_error():
    script = load_script()

    with pytest.raises(script.PackageScriptError, match="exit 3"):
        script.run_command([sys.executable, "-c", "import sys; sys.exit(3)"])
    assert script.run_command([sys.executable, "-c", "print('ok')"]) == "ok\n"


def test_cognovis_release_can_execute_the_script_directly(tmp_path):
    # cognovis-release runs `[script, action, ...]` without an interpreter.
    result = subprocess.run(
        [str(SCRIPT), *build_args("open-brain-cli", "2026.10.1", tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "unknown distribution 'open-brain-cli'" in result.stderr


def test_the_index_credential_is_a_header_no_redirect_carries():
    script = load_script()

    request = script.index_request(
        f"{READ_INDEX_URL}/simple/cognovis-cli-provenance/",
        READ_USERNAME,
        READ_PASSWORD,
    )

    assert request.unredirected_hdrs["Authorization"].startswith("Basic ")
    assert "Authorization" not in request.headers


@pytest.mark.parametrize(
    "target",
    [
        # Another host.
        "https://elsewhere.invalid/simple/cognovis-cli-provenance/",
        # The same host, but plain HTTP.
        "http://index.invalid/api/packages/cognovis/pypi/simple/x/",
        # The same host on another port.
        "https://index.invalid:8443/simple/cognovis-cli-provenance/",
    ],
)
def test_a_redirect_out_of_the_https_origin_is_refused(target):
    script = load_script()
    request = script.index_request(
        f"{READ_INDEX_URL}/simple/cognovis-cli-provenance/",
        READ_USERNAME,
        READ_PASSWORD,
    )

    with pytest.raises(script.PackageScriptError, match="outside its HTTPS origin"):
        script.SameOriginRedirects().redirect_request(
            request, None, 302, "Found", {}, target
        )


def test_a_redirect_within_the_https_origin_keeps_the_credential_unredirected():
    script = load_script()
    request = script.index_request(
        f"{READ_INDEX_URL}/simple/cognovis-cli-provenance",
        READ_USERNAME,
        READ_PASSWORD,
    )

    follow = script.SameOriginRedirects().redirect_request(
        request, None, 301, "Moved", {}, "/api/packages/cognovis/pypi/simple/x/"
    )

    assert follow.full_url == (
        "https://index.invalid/api/packages/cognovis/pypi/simple/x/"
    )
    assert (
        follow.unredirected_hdrs["Authorization"]
        == (request.unredirected_hdrs["Authorization"])
    )
    assert "Authorization" not in follow.headers


def test_reading_the_index_never_sends_the_credential_to_a_redirect_target():
    """A real index answering with a redirect to another origin."""
    import http.server
    import threading

    script = load_script()
    received: list[dict[str, str]] = []

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html></html>")

        def log_message(self, *args):
            pass

    target = http.server.HTTPServer(("127.0.0.1", 0), Target)
    target_url = f"http://127.0.0.1:{target.server_port}/simple/x/"

    class Index(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", target_url)
            self.end_headers()

        def log_message(self, *args):
            pass

    index = http.server.HTTPServer(("127.0.0.1", 0), Index)
    servers = [target, index]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(script.PackageScriptError, match="outside its HTTPS"):
            script.read_index_page(
                f"http://127.0.0.1:{index.server_port}/simple/x/",
                READ_USERNAME,
                READ_PASSWORD,
            )
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()

    assert received == []
