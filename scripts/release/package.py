#!/usr/bin/env python3
"""Build and upload the open-brain Python package for cognovis-release.

cognovis-release (cognovis/cognovis-platform#208) releases the `open-brain`
distribution after a pull request lands. It reads `.cognovis/repo.toml`,
freezes the commit, assigns the CalVer version and runs this script from the
root of the frozen worktree under script contract version 1:

    scripts/release/package.py build   --distribution D --version V --out DIR
    scripts/release/package.py publish --distribution D --version V --dist DIR

`build` refuses a build whose dependencies pin a Cognovis package exactly
(`name==X`) when X is not published on the package index: a pin names a
published version only, and a pin bump follows that package's release in its
own pull request. A Cognovis package is a dependency whose name starts with
`cognovis-` (today `cognovis-cli-provenance`). It reads the simple index at
`COGNOVIS_PACKAGE_INDEX_URL` with `UV_INDEX_COGNOVIS_USERNAME` and
`UV_INDEX_COGNOVIS_PASSWORD`, the only credentials `build` receives. It then
stamps V into python/pyproject.toml (cognovis-release resets the worktree
afterwards) and leaves exactly one wheel of D at V in DIR. It runs no tests or
lint: the repository CI gated the commit before it landed.
`publish` uploads every file of DIR to `COGNOVIS_PACKAGE_INDEX_URL` with the
credentials in `COGNOVIS_PACKAGE_INDEX_USERNAME` and
`COGNOVIS_PACKAGE_INDEX_TOKEN`, handed to twine through its environment only.

Standard library only: cognovis-release executes the file directly.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from html.parser import HTMLParser
from pathlib import Path

import tomllib

REPO_ROOT = Path(__file__).resolve().parents[2]
DISTRIBUTION = "open-brain"
#: The uv project of the distribution, relative to the repository root.
PROJECT_DIRECTORY = "python"
INDEX_URL_VARIABLE = "COGNOVIS_PACKAGE_INDEX_URL"
DEFAULT_INDEX_URL = "https://git.cognovis.de/api/packages/cognovis/pypi"
USERNAME_VARIABLE = "COGNOVIS_PACKAGE_INDEX_USERNAME"
TOKEN_VARIABLE = "COGNOVIS_PACKAGE_INDEX_TOKEN"
READ_USERNAME_VARIABLE = "UV_INDEX_COGNOVIS_USERNAME"
READ_PASSWORD_VARIABLE = "UV_INDEX_COGNOVIS_PASSWORD"
#: A dependency whose normalized name starts with this is a Cognovis package,
#: published on the Cognovis package index.
COGNOVIS_PACKAGE_PREFIX = "cognovis-"

#: Runs one command from the repository root and returns its stdout.
Runner = Callable[..., str]
#: Reads one simple-index project page; None when the index has no such project.
IndexReader = Callable[[str, str, str], "str | None"]


class PackageScriptError(RuntimeError):
    """The package cannot be built or published as asked."""


def check_distribution(name: str) -> None:
    if name != DISTRIBUTION:
        raise PackageScriptError(
            f"unknown distribution {name!r}; this repository builds {DISTRIBUTION}"
        )


def run_command(argv: Sequence[str], env: Mapping[str, str] | None = None) -> str:
    result = subprocess.run(
        list(argv),
        cwd=REPO_ROOT,
        env=None if env is None else dict(env),
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    sys.stdout.write(result.stdout)
    if result.returncode:
        raise PackageScriptError(
            f"{argv[0]} {argv[1]} failed with exit {result.returncode}"
        )
    return result.stdout


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    default = {"http": 80, "https": 443}.get(parts.scheme)
    return parts.scheme, (parts.hostname or "").lower(), parts.port or default


class SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Follow an index redirect only within its HTTPS origin.

    The credential travels as an unredirected header, so urllib never copies
    it to a redirect target. A redirect to another origin or to plain HTTP is
    refused; one within the same HTTPS origin is followed with the credential
    attached again.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        if urllib.parse.urlsplit(target).scheme != "https" or _origin(
            target
        ) != _origin(req.full_url):
            raise PackageScriptError(
                f"the package index redirected {req.full_url} to {target}, "
                "outside its HTTPS origin; the index credential is not sent there"
            )
        follow = super().redirect_request(req, fp, code, msg, headers, target)
        if follow is not None and req.has_header("Authorization"):
            follow.add_unredirected_header(
                "Authorization", req.get_header("Authorization")
            )
        return follow


def index_request(url: str, username: str, password: str) -> urllib.request.Request:
    """A GET of `url` whose basic-auth credential no redirect carries along."""
    request = urllib.request.Request(url)
    credentials = base64.b64encode(f"{username}:{password}".encode()).decode()
    request.add_unredirected_header("Authorization", f"Basic {credentials}")
    return request


def read_index_page(url: str, username: str, password: str) -> str | None:
    """GET one simple-index page with basic auth; None for an unknown project."""
    request = index_request(url, username, password)
    opener = urllib.request.build_opener(SameOriginRedirects())
    try:
        with opener.open(request, timeout=30) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise PackageScriptError(
            f"the package index answered HTTP {exc.code} for {url}"
        ) from None
    except (urllib.error.URLError, OSError) as exc:
        raise PackageScriptError(f"the package index is unreachable: {exc}") from None


def normalized_name(name: str) -> str:
    """The PEP 503 normalized project name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def wheel_stem(distribution: str) -> str:
    return distribution.replace("-", "_").replace(".", "_").lower()


_REQUIREMENT = re.compile(
    r"\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?P<specifiers>[^;]*)"
)


def exact_cognovis_pins(root: Path) -> list[tuple[str, str]]:
    """Every exact `cognovis-*==X` pin in `[project] dependencies`.

    Read from python/pyproject.toml under `root`; the names are normalized.
    """
    manifest = root / PROJECT_DIRECTORY / "pyproject.toml"
    try:
        document = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise PackageScriptError(f"{manifest} cannot be read: {exc}") from None
    dependencies = document.get("project", {}).get("dependencies", [])
    pins: list[tuple[str, str]] = []
    for dependency in dependencies:
        match = _REQUIREMENT.match(str(dependency))
        if match is None:
            continue
        name = normalized_name(match.group("name"))
        if not name.startswith(COGNOVIS_PACKAGE_PREFIX):
            continue
        for specifier in match.group("specifiers").split(","):
            specifier = specifier.strip()
            if specifier.startswith("==") and not specifier.startswith("==="):
                version = specifier[2:].strip()
                if "*" not in version:
                    pins.append((name, version))
    return pins


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.files: list[str] = []

    def handle_starttag(
        self, tag: str, attributes: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() != "a":
            return
        for name, value in attributes:
            if name.lower() == "href" and value:
                path = urllib.parse.urlsplit(value).path
                self.files.append(urllib.parse.unquote(path.rsplit("/", 1)[-1]))


def published_versions(page: str, distribution: str) -> set[str]:
    """The versions of `distribution` a simple-index project page lists."""
    parser = _Links()
    parser.feed(page)
    versions: set[str] = set()
    for filename in parser.files:
        if filename.endswith(".whl"):
            parts = filename[: -len(".whl")].split("-")
            if len(parts) < 3:
                continue
            name, version = parts[0], parts[1]
        else:
            for suffix in (".tar.gz", ".zip"):
                if filename.endswith(suffix):
                    stem = filename[: -len(suffix)]
                    break
            else:
                continue
            name, _, version = stem.rpartition("-")
        if normalized_name(name) == normalized_name(distribution):
            versions.add(normalized_version(version))
    return versions


def require_published_pins(
    root: Path, environ: Mapping[str, str], read_index: IndexReader
) -> None:
    """Refuse a build whose exact Cognovis pin names an unpublished version."""
    pins = exact_cognovis_pins(root)
    if not pins:
        return
    missing = [
        name
        for name in (READ_USERNAME_VARIABLE, READ_PASSWORD_VARIABLE)
        if not environ.get(name)
    ]
    if missing:
        raise PackageScriptError(
            f"{DISTRIBUTION} pins {', '.join(f'{n}=={v}' for n, v in pins)}; "
            f"checking that they are published needs {', '.join(missing)} "
            "in the build environment"
        )
    index = (environ.get(INDEX_URL_VARIABLE) or DEFAULT_INDEX_URL).rstrip("/")
    pages: dict[str, set[str]] = {}
    for package, version in pins:
        if package not in pages:
            page = read_index(
                f"{index}/simple/{package}/",
                environ[READ_USERNAME_VARIABLE],
                environ[READ_PASSWORD_VARIABLE],
            )
            pages[package] = (
                set() if page is None else published_versions(page, package)
            )
        if normalized_version(version) not in pages[package]:
            raise PackageScriptError(
                f"{DISTRIBUTION} pins {package}=={version}, which {index} "
                f"has not published; release {package} first and bump the pin "
                "in its own pull request"
            )


def build(
    version: str,
    out: Path,
    run: Runner,
    *,
    root: Path,
    environ: Mapping[str, str],
    read_index: IndexReader,
) -> None:
    # Every step sees the version the wheel will carry, never the tag spelling.
    version = normalized_version(version)
    require_published_pins(root, environ, read_index)
    run(["uv", "version", version, "--frozen", "--project", PROJECT_DIRECTORY])
    out.mkdir(parents=True, exist_ok=True)
    # uv build adds a .gitignore to its output directory; the contract allows
    # only distribution files in `out`, so the build writes to a staging
    # directory and only the verified wheel moves on.
    with tempfile.TemporaryDirectory(prefix="package-build-") as staging:
        run(["uv", "build", PROJECT_DIRECTORY, "--wheel", "--out-dir", staging])
        wheel = single_wheel(Path(staging), DISTRIBUTION, version)
        shutil.move(str(wheel), out / wheel.name)
    produced = sorted(item.name for item in out.iterdir())
    if produced != [wheel.name]:
        raise PackageScriptError(
            f"{out} must hold exactly the {wheel.name} wheel, but holds {produced}"
        )


def normalized_version(version: str) -> str:
    """`version` as PEP 440 normalization spells it in wheel names and METADATA.

    A calendar version keeps its zero-padded month in the tag only: the build
    stamps `2027.01.1` as `2027.1.1`. Each purely numeric dot segment loses its
    leading zeros; any other segment is left as given.
    """
    return ".".join(
        str(int(segment)) if segment.isdigit() else segment
        for segment in version.split(".")
    )


def single_wheel(directory: Path, distribution: str, version: str) -> Path:
    """The one wheel of `distribution` at `version` the build produced."""
    wheels = sorted(directory.glob("*.whl"))
    if len(wheels) != 1:
        raise PackageScriptError(
            f"uv build must produce exactly one {distribution} wheel, "
            f"produced {[wheel.name for wheel in wheels]}"
        )
    wheel = wheels[0]
    if not wheel.name.startswith(f"{wheel_stem(distribution)}-{version}-"):
        raise PackageScriptError(
            f"uv build produced {wheel.name}, not a {distribution} {version} wheel"
        )
    return wheel


def publish(dist: Path, environ: Mapping[str, str], run: Runner) -> None:
    """Upload every file of `dist`; the credentials never reach argv or output."""
    missing = [
        name
        for name in (INDEX_URL_VARIABLE, USERNAME_VARIABLE, TOKEN_VARIABLE)
        if not environ.get(name)
    ]
    if missing:
        raise PackageScriptError(
            f"publish needs {', '.join(missing)} in its environment"
        )
    files = (
        sorted(item for item in dist.iterdir() if item.is_file())
        if dist.is_dir()
        else []
    )
    if not files:
        raise PackageScriptError(f"{dist} holds no distribution file to publish")
    child = dict(environ)
    child["TWINE_USERNAME"] = environ[USERNAME_VARIABLE]
    child["TWINE_PASSWORD"] = environ[TOKEN_VARIABLE]
    run(
        [
            "uvx",
            "twine",
            "upload",
            "--non-interactive",
            "--disable-progress-bar",
            "--repository-url",
            environ[INDEX_URL_VARIABLE],
            *(str(item) for item in files),
        ],
        env=child,
    )


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="package.py", description=__doc__.splitlines()[0]
    )
    actions = parser.add_subparsers(dest="action", required=True)
    build_parser = actions.add_parser("build")
    build_parser.add_argument("--distribution", required=True)
    build_parser.add_argument("--version", required=True)
    build_parser.add_argument("--out", type=Path, required=True)
    publish_parser = actions.add_parser("publish")
    publish_parser.add_argument("--distribution", required=True)
    publish_parser.add_argument("--version", required=True)
    publish_parser.add_argument("--dist", type=Path, required=True)
    return parser.parse_args(list(argv))


def main(
    argv: Sequence[str] | None = None,
    *,
    run: Runner = run_command,
    read_index: IndexReader = read_index_page,
    root: Path = REPO_ROOT,
) -> int:
    arguments = parse_arguments(sys.argv[1:] if argv is None else argv)
    try:
        check_distribution(arguments.distribution)
        if arguments.action == "build":
            build(
                arguments.version,
                arguments.out,
                run,
                root=root,
                environ=os.environ,
                read_index=read_index,
            )
        else:
            publish(arguments.dist, os.environ, run)
    except PackageScriptError as exc:
        print(f"package.py: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
