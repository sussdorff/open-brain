"""Configuration for the host-local disk indexer.

The configuration is a TOML file on the host that owns the disk. It declares
allowlisted roots; everything else about what may be read is fixed in code
(the hard denylist cannot be relaxed by configuration).
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_MAX_FILE_BYTES = 2_000_000

# Directory names that are never entered, wherever they occur.
HARD_DENY_DIR_NAMES: tuple[str, ...] = (".ssh", ".config", ".gnupg")
# Path component sequences that are never entered.
HARD_DENY_DIR_SEQUENCES: tuple[tuple[str, ...], ...] = (
    ("Library", "Keychains"),
    ("Library", "Accounts"),
)
# File-name prefix that is never read (".env", ".env.local", ...).
HARD_DENY_FILE_PREFIX = ".env"


class ConfigError(ValueError):
    """Raised for a disk indexer configuration that must not run."""


def hard_deny_reason(parts: tuple[str, ...], is_dir: bool) -> str | None:
    """Return the hard-deny rule matching a relative or absolute path, if any."""
    for name in parts if is_dir else parts[:-1]:
        if name in HARD_DENY_DIR_NAMES:
            return f"hard_deny:{name}"
    for seq in HARD_DENY_DIR_SEQUENCES:
        span = len(seq)
        candidates = parts if is_dir else parts[:-1]
        for i in range(len(candidates) - span + 1):
            if tuple(candidates[i : i + span]) == seq:
                return "hard_deny:" + "/".join(seq)
    if not is_dir and parts and parts[-1].startswith(HARD_DENY_FILE_PREFIX):
        return f"hard_deny:{HARD_DENY_FILE_PREFIX}*"
    return None


@dataclass(frozen=True)
class DiskRootConfig:
    """One allowlisted root on this host."""

    root_id: str
    path: Path


@dataclass(frozen=True)
class DiskIndexConfig:
    """Declared roots plus the personal-repository exclusions."""

    index_path: Path
    host: str
    roots: tuple[DiskRootConfig, ...] = ()
    personal_repo_paths: tuple[Path, ...] = ()
    opt_in_personal: tuple[Path, ...] = ()
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    extra_text_suffixes: tuple[str, ...] = field(default=())

    def validate(self) -> None:
        if not self.host or ":" in self.host:
            raise ConfigError("host must be a non-empty name without ':'")
        if self.max_file_bytes <= 0:
            raise ConfigError("max_file_bytes must be positive")
        seen: set[str] = set()
        index_path = self.index_path.expanduser().resolve()
        for root in self.roots:
            if not root.root_id or ":" in root.root_id or "/" in root.root_id:
                raise ConfigError(f"root id {root.root_id!r} must be non-empty without ':' or '/'")
            if root.root_id in seen:
                raise ConfigError(f"duplicate root id {root.root_id!r}")
            seen.add(root.root_id)
            resolved = root.path.expanduser().resolve()
            if hard_deny_reason(resolved.parts, is_dir=True):
                raise ConfigError(f"root {root.root_id!r} lies in a hard-denied location: {resolved}")
            if index_path == resolved or resolved in index_path.parents:
                raise ConfigError(
                    f"index_path {index_path} must lie outside root {root.root_id!r} ({resolved})"
                )


_TOP_LEVEL_KEYS = {
    "index_path",
    "host",
    "roots",
    "personal_repo_registry",
    "personal_repo_paths",
    "opt_in_personal",
    "max_file_bytes",
    "extra_text_suffixes",
}
_ROOT_KEYS = {"id", "path"}


def _path(value: Any, field_name: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{field_name} must be a non-empty string path")
    return Path(value).expanduser()


def personal_repo_paths_from_registry(registry_path: Path) -> tuple[Path, ...]:
    """Read `ccore repo list --json` output and return paths marked personal."""
    try:
        payload = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"personal_repo_registry {registry_path} is unreadable: {exc}") from exc
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    repos = data.get("repositories", []) if isinstance(data, dict) else data
    if not isinstance(repos, list):
        raise ConfigError("personal_repo_registry must list repositories")
    paths: list[Path] = []
    for repo in repos:
        if isinstance(repo, dict) and repo.get("excluded") == "personal" and repo.get("path"):
            paths.append(Path(str(repo["path"])).expanduser())
    return tuple(paths)


def read_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc


def load_disk_index_config(path: Path) -> DiskIndexConfig:
    """Load and validate the disk indexer TOML configuration."""
    return parse_disk_index_config(read_toml(path))


def parse_disk_index_config(raw: dict[str, Any]) -> DiskIndexConfig:
    """Validate a disk indexer table (a file's top level or a plane's [disk])."""
    unknown = sorted(set(raw) - _TOP_LEVEL_KEYS)
    if unknown:
        raise ConfigError(f"unknown config keys: {', '.join(unknown)}")
    roots: list[DiskRootConfig] = []
    for item in raw.get("roots", []):
        if not isinstance(item, dict):
            raise ConfigError("each [[roots]] entry must be a table")
        extra = sorted(set(item) - _ROOT_KEYS)
        if extra:
            raise ConfigError(f"unknown root keys: {', '.join(extra)}")
        roots.append(DiskRootConfig(root_id=str(item.get("id", "")), path=_path(item.get("path"), "roots.path")))
    personal: list[Path] = [_path(p, "personal_repo_paths") for p in raw.get("personal_repo_paths", [])]
    if "personal_repo_registry" in raw:
        personal.extend(
            personal_repo_paths_from_registry(_path(raw["personal_repo_registry"], "personal_repo_registry"))
        )
    config = DiskIndexConfig(
        index_path=_path(raw.get("index_path"), "index_path"),
        host=str(raw.get("host", "")),
        roots=tuple(roots),
        personal_repo_paths=tuple(personal),
        opt_in_personal=tuple(_path(p, "opt_in_personal") for p in raw.get("opt_in_personal", [])),
        max_file_bytes=int(raw.get("max_file_bytes", DEFAULT_MAX_FILE_BYTES)),
        extra_text_suffixes=tuple(str(s).lower() for s in raw.get("extra_text_suffixes", [])),
    )
    config.validate()
    return config
