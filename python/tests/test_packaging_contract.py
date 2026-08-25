"""Regression tests for the installed Open Brain console entrypoint."""

import subprocess
import tomllib
import zipfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_regression_python_package_declares_ob_console_script() -> None:
    pyproject = tomllib.loads(
        (REPO_ROOT / "python" / "pyproject.toml").read_text(encoding="utf-8")
    )

    assert pyproject["project"]["scripts"]["ob"] == "open_brain.cli.main:main"


def test_wheel_declares_the_exact_shared_provenance_dependency(tmp_path: Path) -> None:
    """The distributable wheel keeps build identity support at runtime."""
    output_directory = tmp_path / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(output_directory)],
        cwd=REPO_ROOT / "python",
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(output_directory.glob("open_brain-*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        metadata_path = next(
            path for path in archive.namelist() if path.endswith(".dist-info/METADATA")
        )
        metadata = archive.read(metadata_path).decode("utf-8")

    assert "Requires-Dist: cognovis-cli-provenance==2026.8.23" in metadata


def test_regression_docker_builder_installs_project_console_script() -> None:
    """The runtime virtualenv must contain the declared `ob` console script."""
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    source_copy = dockerfile.index("COPY python/src ./src")
    project_install = dockerfile.find("uv sync --frozen --no-dev", source_copy)

    assert project_install > source_copy
    assert "--no-install-project" not in dockerfile[project_install:].splitlines()[0]


def test_docker_private_dependency_credentials_are_ephemeral_build_secrets() -> None:
    """Private package access must not persist in an image layer or runtime env."""
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    workflow = (
        REPO_ROOT / ".github" / "workflows" / "docker-publish.yml"
    ).read_text(encoding="utf-8")

    assert dockerfile.startswith("# syntax=docker/dockerfile:1.10\n")
    assert dockerfile.count("id=uv_index_cognovis_username,env=UV_INDEX_COGNOVIS_USERNAME") == 2
    assert dockerfile.count("id=uv_index_cognovis_password,env=UV_INDEX_COGNOVIS_PASSWORD") == 2
    assert "ARG UV_INDEX_COGNOVIS_" not in dockerfile
    assert "ENV UV_INDEX_COGNOVIS_" not in dockerfile
    assert "uv_index_cognovis_username=malte" in workflow
    assert "uv_index_cognovis_password=${{ secrets.PACKAGE_REGISTRY_READ_TOKEN }}" in workflow
