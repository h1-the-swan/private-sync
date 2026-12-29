"""An index with whole directories as entries, as git makes it for a sparse checkout.

git writes tree objects into a repository to expand such an index, or sets the time of
those that are there. Nothing here may do that in the source.
"""

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from backup_helpers import Backups
from json_helpers import run_json
from project_helpers import git, make_repo, tree_state, write

from private_sync.git_status import index_entries

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

FILES = {
    ".gitignore": "*.env\n",
    "in/a.txt": "a\n",
    "in/b.txt": "b\n",
    "other/c.txt": "c\n",
    "out/deep/edited.txt": "old\n",
    "out/deep/gone.txt": "gone\n",
    "out/deep/same.txt": "same\n",
    # `.git` has a directory with this name, where some commands run.
    "info/x.txt": "x\n",
}


@pytest.fixture
def repo(home: Path) -> Path:
    """One with files outside of the sparse area, and staged content. git has no tree
    objects for that, so any that it writes are new."""
    repo = make_repo(home / "code" / "api", FILES)
    make_sparse(repo)
    return repo


def make_sparse(repo: Path) -> None:
    git(repo, "sparse-checkout", "set", "--cone", "--sparse-index", "in")
    write(repo / "in" / "staged.txt", "staged\n")
    git(repo, "add", "in")
    write(repo / "in" / "b.txt", "edited\n")
    write(repo / "out" / "deep" / "edited.txt", "new\n")
    write(repo / "out" / "deep" / "same.txt", "same\n")
    write(repo / "out" / "deep" / "untracked.txt", "untracked\n")
    write(repo / "out" / "deep" / "secret.env", "TOKEN=1\n")
    # The extension that such an index has.
    assert b"sdir" in index_of(repo).read_bytes()


def index_of(checkout: Path) -> Path:
    return checkout / git(checkout, "rev-parse", "--git-path", "index").strip()


def set_old_times(repo: Path) -> None:
    """So that a new time shows, whatever the clock does."""
    for path in (repo / ".git").rglob("*"):
        if path.is_file() and path.name != "index":
            os.utime(path, (1_600_000_000, 1_600_000_000))


def with_whole_index(repo: Path, place: Path) -> Path:
    """A copy whose index git has expanded, which it may do there."""
    shutil.copytree(repo, place, symlinks=True)
    git(place, "config", "--worktree", "index.sparse", "false")
    git(place, "update-index", "--force-write-index")
    assert b"sdir" not in index_of(place).read_bytes()
    return place


def nothing_special(repo: Path) -> None:
    pass


def nothing_outside(repo: Path) -> None:
    shutil.rmtree(repo / "out")


def files_outside_are_expected(repo: Path) -> None:
    git(repo, "config", "sparse.expectFilesOutsideOfPatterns", "true")


def sparse_checkout_is_off(repo: Path) -> None:
    git(repo, "config", "--worktree", "core.sparseCheckout", "false")


def list_of_directories_is_gone(repo: Path) -> None:
    (repo / ".git" / "info" / "sparse-checkout").unlink()


def list_has_other_patterns(repo: Path) -> None:
    write(repo / ".git" / "info" / "sparse-checkout", "*.txt\n")


def whole_index_that_may_be_shortened(repo: Path) -> None:
    """git then puts directories into it in memory, whenever it reads it."""
    git(repo, "config", "--worktree", "index.sparse", "false")
    git(repo, "update-index", "--force-write-index")
    git(repo, "config", "--worktree", "index.sparse", "true")
    assert b"sdir" not in index_of(repo).read_bytes()


KINDS = [
    nothing_special,
    nothing_outside,
    files_outside_are_expected,
    sparse_checkout_is_off,
    list_of_directories_is_gone,
    list_has_other_patterns,
    whole_index_that_may_be_shortened,
]


def facts(plan: dict) -> list[dict]:
    """What a plan says about files and unsaved work. The estimate for the history isn't
    the same, because git has more tree objects once it has expanded an index."""
    files = [(it["layer"], it["files"]) for it in plan["layers"]]
    return [files, plan["problems"], plan["only_here"]]


@pytest.mark.parametrize("change", KINDS)
def test_commands_write_nothing_into_the_source(
    change: Callable[[Path], None],
    repo: Path,
    backups: Backups,
    capsys: pytest.CaptureFixture[str],
    explain,
    tmp_path: Path,
) -> None:
    change(repo)
    set_old_times(repo)
    before = tree_state(repo)

    previewed = run_json(capsys, "preview", str(repo), "--json").preview
    assert tree_state(repo) == before
    explained = explain(repo / "in" / "staged.txt")
    assert tree_state(repo) == before
    backup = backups.run(repo)
    assert (backup.code, backup.err) == (0, ""), backup.out
    assert tree_state(repo) == before
    key = ("--key", str(backups.key_file))
    compared = backups.outcome("compare", str(backup.archive), str(repo), *key)
    assert tree_state(repo) == before

    assert compared.code == 0
    assert "Nothing that is compared is missing or different here" in compared.out
    assert explained.layer == "unsaved"
    if change is not whole_index_that_may_be_shortened:
        whole = with_whole_index(repo, tmp_path / "whole")
        expected = run_json(capsys, "preview", str(whole), "--json").preview
        assert facts(previewed) == facts(expected)
    assert backups.leftovers() == []


def test_files_outside_of_the_sparse_area(
    repo: Path, preview, explain, capsys, backups: Backups, tmp_path: Path
) -> None:
    out = repo / "out" / "deep"

    result = preview(repo)

    assert result.code == 0
    # The staged file, and those that are edited or untracked, also outside.
    assert result.layer("unsaved")[0] == "4"
    assert result.layer("small-private")[0] == "1"
    assert explain(out / "edited.txt").reason == "modified"
    assert explain(out / "same.txt").layer == "history"
    assert explain(out / "untracked.txt").reason == "untracked"
    ignored = run_json(capsys, "explain", str(out / "secret.env"), "--json")
    assert ".gitignore" in json.dumps(ignored.explanation["gitignore_rule"])

    backup = backups.run(repo)
    assert backups.restore(backup.archive, tmp_path / "new").code == 0
    copy = tmp_path / "new" / "api"
    assert (copy / "out/deep/edited.txt").read_text() == "new\n"
    assert (copy / "out/deep/untracked.txt").read_text() == "untracked\n"
    assert not (copy / "out/deep/gone.txt").exists()
    assert not (copy / "other").exists()
    options = ("status", "--porcelain=v2", "--untracked-files=all", "--ignored")
    expected = git(repo, *options)
    assert "out/deep/edited.txt" in expected
    assert git(copy, *options) == expected
    # What was saved for the user to look at is what git says there.
    saved = backup.unpack(tmp_path / "unpacked").root / "git" / "main" / "status"
    changes = [it for it in saved.read_text().splitlines() if not it.startswith("#")]
    assert changes == git(repo, "status", "--porcelain=v2").splitlines()


def test_linked_worktree(repo: Path, preview, backups: Backups) -> None:
    linked = repo.parent / "linked"
    git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
    git(linked, "sparse-checkout", "disable")
    make_sparse(linked)
    set_old_times(repo)
    before = tree_state(repo.parent)

    result = preview(repo)
    backup = backups.run(linked)

    assert tree_state(repo.parent) == before
    assert (result.code, backup.code) == (0, 0)
    assert result.layer("unsaved")[0] == "8"


def test_unchanged_files_behind_a_filter(repo: Path, explain) -> None:
    """git knows them by the times in the index, which it must still have."""
    git(repo, "config", "filter.upper.clean", "tr a-z A-Z")
    git(repo, "config", "filter.upper.smudge", "cat")
    write(repo / "in" / ".gitattributes", "*.up filter=upper\n")
    write(repo / "in" / "a.up", "text\n")
    git(repo, "add", "in")
    git(repo, "commit", "-q", "-m", "filtered")
    later = os.stat(index_of(repo)).st_mtime + 10
    os.utime(index_of(repo), (later, later))
    assert b"sdir" in index_of(repo).read_bytes()

    reason = explain(repo / "in" / "a.up").reason

    assert "tracked and unchanged, but git stores it through a filter" in reason


@pytest.mark.parametrize("version", ["2", "4"])
@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_index_formats(
    version: str, object_format: str, tmp_path: Path, preview
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main", f"--object-format={object_format}")
    long = "/".join(["n" * 200] * 21)  # Longer than an index has room to say.
    try:
        for name in ("in/a.txt", "in/b.txt", "out/é\n.txt", "out/sub/x", "z.txt"):
            write(repo / name, name)
        blob = git(repo, "hash-object", "-w", "z.txt").strip()
        for name in (long, f"out/{long}"):
            info = f"100755,{blob},{name}"
            git(repo, "update-index", "--add", "--cacheinfo", info)
    except (OSError, UnicodeError):
        pytest.skip("the file system refuses such names")
    git(repo, "add", "in", "out/é\n.txt", "out/sub/x", "z.txt")
    git(repo, "commit", "-q", "-m", "one")
    git(repo, "sparse-checkout", "set", "--cone", "--sparse-index", "in")
    git(repo, "update-index", f"--index-version={version}")
    write(repo / "in" / "later.txt", "later")
    git(repo, "add", "-N", "in/later.txt")
    git(repo, "update-index", "--assume-unchanged", "in/a.txt")
    assert b"sdir" in index_of(repo).read_bytes()
    set_old_times(repo)
    before = tree_state(repo)

    entries = index_entries(repo)

    assert tree_state(repo) == before
    whole = with_whole_index(repo, tmp_path / "whole")
    assert entries == index_entries(whole)
    assert any(entry.path == f"out/{long}" for entry in entries)
    assert preview(repo).code == 0


def test_damaged_index(repo: Path, preview) -> None:
    content = index_of(repo).read_bytes()
    index_of(repo).write_bytes(content[:100] + b"sdir")

    result = preview(repo)

    assert result.code == 1
    assert "the index of a sparse checkout can't be read" in result.out


@pytest.mark.parametrize("is_linked", [False, True])
def test_cache_inside_the_project(
    is_linked: bool, repo: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    if is_linked:
        linked = repo.parent / "linked"
        git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
        git(repo, "sparse-checkout", "disable")
        assert b"sdir" in index_of(linked).read_bytes()
        repo = linked
    monkeypatch.setenv("XDG_CACHE_HOME", str(repo / "cache"))
    before = tree_state(repo)

    result = preview(repo)

    assert tree_state(repo) == before
    assert result.code == 1
    assert "Set XDG_CACHE_HOME to another place" in result.out
