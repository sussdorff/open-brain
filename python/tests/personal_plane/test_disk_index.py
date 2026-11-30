"""Host-local read-only disk indexer: denylist, coverage ledger, verbatim spans."""

from __future__ import annotations

import dataclasses
import json
import os
import socket
import stat
from pathlib import Path

import pytest

from open_brain.personal_plane.config import (
    ConfigError,
    DiskIndexConfig,
    DiskRootConfig,
    load_disk_index_config,
)
from open_brain.personal_plane.coverage import LedgerError, check_ledger
from open_brain.personal_plane.disk_index import DiskIndex, verify_span


def _write(path: Path, text: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    _write(root / "notes" / "steuer.md", "# Steuer 2024\n\nDer Steuerbescheid kam am 3. März.\n\nWir haben Einspruch eingelegt.\n")
    _write(root / "notes" / "trip.txt", "Flight to Lisbon booked for the conference in May.\n")
    _write(root / ".ssh" / "id_ed25519", "PRIVATE KEY")
    _write(root / ".config" / "app" / "settings.toml", "token = 'x'")
    _write(root / "Library" / "Keychains" / "login.keychain-db", b"\x00\x01")
    _write(root / "Library" / "Accounts" / "Accounts4.sqlite", b"\x00\x02")
    _write(root / "project" / ".env.local", "SECRET=1")
    _write(root / "project" / ".env", "SECRET=2")
    _write(root / "project" / "README.md", "Project readme about invoices.\n")
    _write(root / "project" / ".git" / "HEAD", "ref: refs/heads/main\n")
    _write(root / "personal-repo" / "diary.md", "Private diary entry.\n")
    _write(root / "vault.kdbx", b"KDBX")
    _write(root / "photo.jpg", b"\xff\xd8\xff\xe0")
    _write(root / "blob.txt", b"abc\x00def")
    _write(root / "latin.txt", "Grüße aus Köln".encode("cp1252"))
    os.symlink(root / "notes" / "trip.txt", root / "link.txt")
    return root


def _config(tmp_path: Path, root: Path, **kwargs) -> DiskIndexConfig:
    return DiskIndexConfig(
        index_path=tmp_path / "state" / "disk-index.sqlite3",
        host="testhost",
        roots=(DiskRootConfig(root_id="home", path=root),),
        personal_repo_paths=kwargs.pop("personal_repo_paths", (root / "personal-repo",)),
        opt_in_personal=kwargs.pop("opt_in_personal", ()),
        **kwargs,
    )


def test_index_applies_hard_denylist_and_closes_ledger(tmp_path: Path, tree: Path) -> None:
    index = DiskIndex(_config(tmp_path, tree))
    ledgers = index.refresh()
    ledger = ledgers["home"]

    assert ledger.unknown == 0
    assert ledger.indexed + ledger.excluded_by_rule + ledger.failed_with_reason == ledger.discovered
    check_ledger(ledger)  # does not raise

    outcomes = index.entry_outcomes("home")
    assert outcomes[".ssh"] == ("excluded_by_rule", "hard_deny:.ssh")
    assert outcomes[".config"] == ("excluded_by_rule", "hard_deny:.config")
    assert outcomes["Library/Keychains"] == ("excluded_by_rule", "hard_deny:Library/Keychains")
    assert outcomes["Library/Accounts"] == ("excluded_by_rule", "hard_deny:Library/Accounts")
    assert outcomes["project/.env.local"] == ("excluded_by_rule", "hard_deny:.env*")
    assert outcomes["project/.env"] == ("excluded_by_rule", "hard_deny:.env*")
    assert outcomes["project/.git"] == ("excluded_by_rule", "vcs_metadata")
    assert outcomes["personal-repo"] == ("excluded_by_rule", "personal_repo")
    assert outcomes["vault.kdbx"] == ("excluded_by_rule", "encrypted_or_credential_container")
    assert outcomes["photo.jpg"] == ("excluded_by_rule", "unsupported_type")
    assert outcomes["blob.txt"] == ("excluded_by_rule", "binary_content")
    assert outcomes["link.txt"] == ("excluded_by_rule", "symlink")
    assert outcomes["notes/steuer.md"] == ("indexed", None)
    assert outcomes["latin.txt"] == ("indexed", None)
    # Nothing under a denied directory is ever enumerated.
    assert not any(path.startswith(".ssh/") for path in outcomes)
    assert ledger.source_offline is False
    assert ledger.snapshot_at is not None


def test_denied_content_is_never_searchable(tmp_path: Path, tree: Path) -> None:
    index = DiskIndex(_config(tmp_path, tree))
    index.refresh()
    assert index.search("PRIVATE KEY") == []
    assert index.search("SECRET") == []
    assert index.search("diary") == []


def test_personal_repo_opt_in_indexes_it(tmp_path: Path, tree: Path) -> None:
    index = DiskIndex(_config(tmp_path, tree, opt_in_personal=(tree / "personal-repo",)))
    index.refresh()
    hits = index.search("diary")
    assert [hit.rel_path for hit in hits] == ["personal-repo/diary.md"]


def test_read_time_policy_hides_rows_a_new_policy_excludes(tmp_path: Path, tree: Path) -> None:
    opted_in = DiskIndex(_config(tmp_path, tree, opt_in_personal=(tree / "personal-repo",)))
    opted_in.refresh()
    hit = opted_in.search("diary")[0]
    assert opted_in.get_document(hit.source_id) is not None

    withdrawn = DiskIndex(_config(tmp_path, tree))  # opt-in withdrawn, no refresh yet
    assert withdrawn.search("diary") == []
    assert withdrawn.get_document(hit.source_id) is None

    other = tmp_path / "other"
    _write(other / "x.md", "unrelated")
    unrooted = DiskIndex(
        dataclasses.replace(_config(tmp_path, tree), roots=(DiskRootConfig(root_id="other", path=other),))
    )
    assert unrooted.get_document(opted_in.search("Lisbon")[0].source_id) is None


def test_root_id_repointed_to_another_directory_hides_old_snapshot(tmp_path: Path, tree: Path) -> None:
    first = DiskIndex(_config(tmp_path, tree))
    first.refresh()
    hit = first.search("Lisbon")[0]

    other = tmp_path / "other"
    _write(other / "x.md", "unrelated words")
    repointed = DiskIndex(_config(tmp_path, other))  # same root id "home", new directory
    assert repointed.search("Lisbon") == []
    assert repointed.get_document(hit.source_id) is None
    ledger = repointed.ledgers()["home"]
    assert ledger.snapshot_at is None and ledger.discovered == 0  # no old directory's coverage
    assert ledger.root_path == str(other)
    repointed.refresh()
    assert repointed.count_documents(hit.source_id) == 0  # the old directory's snapshot is gone
    assert [h.rel_path for h in repointed.search("unrelated")] == ["x.md"]


def test_search_returns_verbatim_spans_de_and_en(tmp_path: Path, tree: Path) -> None:
    index = DiskIndex(_config(tmp_path, tree))
    index.refresh()

    de_hits = index.search("Steuerbescheid März")
    assert de_hits, "German query must match"
    hit = de_hits[0]
    assert hit.rel_path == "notes/steuer.md"
    content = (tree / "notes" / "steuer.md").read_text(encoding="utf-8")
    assert content[hit.start_char : hit.end_char] == hit.text
    assert "Steuerbescheid" in hit.text
    assert hit.source_id == "disk:testhost:home:notes/steuer.md"
    assert hit.location.startswith("notes/steuer.md#L")
    assert len(hit.revision) == 64
    assert verify_span(content, hit.start_char, hit.end_char, hit.text)

    # Diacritic-insensitive and compound-part matching for German.
    assert index.search("marz")[0].rel_path == "notes/steuer.md"
    assert index.search("bescheid")[0].rel_path == "notes/steuer.md"

    en_hits = index.search("Lisbon conference")
    assert en_hits[0].rel_path == "notes/trip.txt"


def test_indexing_is_read_only_and_keeps_index_outside_roots(tmp_path: Path, tree: Path) -> None:
    target = tree / "notes" / "steuer.md"
    before = target.stat()
    target.chmod(stat.S_IRUSR)
    index = DiskIndex(_config(tmp_path, tree))
    index.refresh()
    after = target.stat()
    assert after.st_mtime_ns == before.st_mtime_ns
    assert target.read_text(encoding="utf-8").startswith("# Steuer")
    assert not any(p.suffix == ".sqlite3" for p in tree.rglob("*") if not p.is_symlink())

    with pytest.raises(ConfigError, match="index_path"):
        DiskIndex(
            DiskIndexConfig(
                index_path=tree / "index.sqlite3",
                host="h",
                roots=(DiskRootConfig(root_id="home", path=tree),),
            )
        )


def test_root_inside_hard_denied_location_is_rejected(tmp_path: Path, tree: Path) -> None:
    with pytest.raises(ConfigError, match="hard-denied"):
        DiskIndexConfig(
            index_path=tmp_path / "i.sqlite3",
            host="h",
            roots=(DiskRootConfig(root_id="ssh", path=tree / ".ssh"),),
        ).validate()


def test_unreadable_file_is_failed_with_reason(tmp_path: Path, tree: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads every file")
    locked = _write(tree / "notes" / "locked.md", "secret")
    locked.chmod(0)
    try:
        ledger = DiskIndex(_config(tmp_path, tree)).refresh()["home"]
    finally:
        locked.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert ledger.failed_by_reason == {"permission_denied": 1}
    assert ledger.unknown == 0


def test_offline_root_reports_source_offline_and_keeps_snapshot(tmp_path: Path, tree: Path) -> None:
    config = _config(tmp_path, tree)
    index = DiskIndex(config)
    first = index.refresh()["home"]
    moved = tmp_path / "unmounted"
    tree.rename(moved)
    second = index.refresh()["home"]
    assert second.source_offline is True
    assert second.snapshot_at == first.snapshot_at
    assert second.discovered == first.discovered
    assert second.snapshot_age_seconds is not None and second.snapshot_age_seconds >= 0
    # The previous snapshot stays searchable and says it is stale.
    assert index.search("Lisbon")[0].rel_path == "notes/trip.txt"


def test_removed_files_leave_the_index(tmp_path: Path, tree: Path) -> None:
    index = DiskIndex(_config(tmp_path, tree))
    index.refresh()
    (tree / "notes" / "trip.txt").unlink()
    (tree / "link.txt").unlink()
    index.refresh()
    assert index.search("Lisbon") == []


def test_purge_removes_source_and_ledger_marks_revoked(tmp_path: Path, tree: Path) -> None:
    index = DiskIndex(_config(tmp_path, tree), revoked=lambda source_id: source_id.endswith("trip.txt"))
    ledger = index.refresh()["home"]
    assert index.entry_outcomes("home")["notes/trip.txt"] == ("excluded_by_rule", "revoked")
    assert index.search("Lisbon") == []
    assert ledger.unknown == 0


def test_check_ledger_rejects_open_ledger(tmp_path: Path, tree: Path) -> None:
    ledger = DiskIndex(_config(tmp_path, tree)).refresh()["home"]
    broken = dataclasses.replace(ledger, discovered=ledger.discovered + 1)
    with pytest.raises(LedgerError, match="unknown"):
        check_ledger(broken)


def test_index_and_search_make_no_network_connection(tmp_path: Path, tree: Path, monkeypatch) -> None:
    calls: list[object] = []

    def deny(*args, **kwargs):
        calls.append(args)
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket.socket, "connect_ex", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    index = DiskIndex(_config(tmp_path, tree))
    index.refresh()
    index.search("Steuer")
    index.ledgers()
    assert calls == []


def test_load_config_from_toml_with_registry(tmp_path: Path, tree: Path) -> None:
    registry = tmp_path / "repos.json"
    registry.write_text(
        json.dumps(
            {
                "data": {
                    "repositories": [
                        {"key": "me/diary", "excluded": "personal", "path": str(tree / "personal-repo")},
                        {"key": "me/work", "path": str(tree / "project")},
                        {"key": "x/y", "excluded": "personal", "path": None},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    config_path = tmp_path / "disk.toml"
    config_path.write_text(
        f'''
index_path = "{tmp_path / 'state' / 'i.sqlite3'}"
host = "solaris"
personal_repo_registry = "{registry}"
opt_in_personal = []

[[roots]]
id = "home"
path = "{tree}"
''',
        encoding="utf-8",
    )
    config = load_disk_index_config(config_path)
    assert config.host == "solaris"
    assert config.personal_repo_paths == (tree / "personal-repo",)
    assert config.roots[0].root_id == "home"


def test_unknown_config_keys_are_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "disk.toml"
    config_path.write_text('index_path = "/tmp/x"\nhost = "h"\ndeny_override = [".ssh"]\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="deny_override"):
        load_disk_index_config(config_path)
