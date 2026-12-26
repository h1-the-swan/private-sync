"""Save and restore stashes, the index, operations in progress, config and hooks."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from backup_helpers import Backups, Outcome
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)


def try_git(repo: Path, *args: str, **environment: str) -> subprocess.CompletedProcess:
    """Run git where it may stop, as for a conflict."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        env={**os.environ, "GIT_EDITOR": "true", **environment},
    )  # fmt: skip


def status(repo: Path) -> str:
    return git(
        repo, "status", "--porcelain=v2", "--branch", "--show-stash",
        "--untracked-files=all",
    )  # fmt: skip


def flags(repo: Path) -> str:
    # git takes the mode of a file that was added with `-N` from the disk later on.
    return git(repo, "ls-files", "--stage", "-v").replace(
        "100755 e69de29b", "100644 e69de29b"
    )


def stashes(repo: Path) -> str:
    return git(repo, "stash", "list", "--date=raw", "--format=%H %gd %gs %gn %ge")


class Copy:
    """A restored Project, and one made with the commands in RESTORE.md."""

    def __init__(self, root: Path, outcome: Outcome, by_hand: Path) -> None:
        self.root = root
        self.outcome = outcome
        self.main = root / "api"
        self.linked = root / "linked"
        self.by_hand = by_hand / "restored"
        self.linked_by_hand = by_hand / "restored-worktrees" / "linked"


@pytest.fixture
def repo(home: Path) -> Path:
    files = {"a.txt": "a\n", "b.txt": "b\n", "c.txt": "c\n", "d/e.txt": "e\n"}
    repo = make_repo(home / "code" / "api", files)
    git(repo, "worktree", "add", "-q", "-b", "feature", str(home / "code" / "linked"))
    return repo


@pytest.fixture
def linked(repo: Path) -> Path:
    return repo.parent / "linked"


@pytest.fixture
def round_trip(repo: Path, linked: Path, tmp_path: Path, backups: Backups):
    """Back up the Project, check the Archive and restore it in both ways."""

    def run(*, by_hand: bool = True) -> Copy:
        before = tree_state(repo.parent)
        backup = backups.run(repo)
        assert (backup.code, backup.err) == (0, ""), backup.out
        assert tree_state(repo.parent) == before
        assert backups.verify(backup.archive).code == 0
        outcome = backups.restore(backup.archive, tmp_path / "new")
        assert outcome.code == 0, outcome.out
        copy = Copy(tmp_path / "new", outcome, tmp_path / "unpacked")
        unpacked = backup.unpack(tmp_path / "unpacked")
        checkouts = [(repo, copy.main), (linked, copy.linked)]
        if by_hand:
            unpacked.follow_instructions()
            checkouts += [(repo, copy.by_hand), (linked, copy.linked_by_hand)]
        for original, restored in checkouts:
            expected = status(original)
            if by_hand and restored in (copy.by_hand, copy.linked_by_hand):
                # The upstream is in git's config, which the commands leave out.
                assert _without_branch(status(restored)) == _without_branch(expected)
            else:
                assert status(restored) == expected
            assert flags(restored) == flags(original)
            assert git(restored, "fsck", "--no-dangling") == ""
            assert "private-sync" not in git(restored, "for-each-ref")
        assert git(copy.main, "for-each-ref") == git(repo, "for-each-ref")
        return copy

    return run


def _without_branch(text: str) -> list[str]:
    return [
        line
        for line in text.splitlines()
        if not line.startswith(("# branch.upstream", "# branch.ab"))
    ]


# Stashes.


def test_stashes_keep_their_order_messages_and_dates(repo: Path, round_trip) -> None:
    for number in range(3):
        write(repo / "a.txt", f"stash {number}")
        write(repo / f"new{number}.txt", "untracked")
        environment = {
            "GIT_COMMITTER_DATE": f"@{1_600_000_000 + number} +0530",
            "GIT_COMMITTER_NAME": f"Zoë {number}",
        }
        options = ["--include-untracked"] if number else []
        message = f"it's <number> {number} ü"
        try_git(repo, "stash", "push", *options, "-m", message, **environment)
        (repo / f"new{number}.txt").unlink(missing_ok=True)

    copy = round_trip()

    expected = stashes(repo)
    assert expected.count("\n") == 3
    assert "stash@{1600000002 +0530} On main: it's <number> 2 ü Zoë 2" in expected
    assert stashes(copy.main) == expected
    by_hand = git(copy.by_hand, "stash", "list", "--date=raw")
    assert by_hand == git(repo, "stash", "list", "--date=raw")
    assert "Stashes: 3\n" in copy.outcome.out
    git(copy.main, "stash", "drop")
    (copy.main / "new1.txt").unlink(missing_ok=True)
    git(copy.main, "stash", "pop")
    assert (copy.main / "a.txt").read_text() == "stash 1"
    assert (copy.main / "new1.txt").read_text() == "untracked"


def test_stash_without_a_reflog(repo: Path, round_trip) -> None:
    for text in ("lost", "kept"):
        write(repo / "a.txt", text)
        git(repo, "stash", "push", "-m", text)
    commit = git(repo, "rev-parse", "stash").strip()
    (repo / ".git" / "logs" / "refs" / "stash").unlink()

    # git doesn't list this one, though it is there.
    assert stashes(repo) == ""
    before = tree_state(repo)
    copy = _restore_without_comparing(round_trip)
    assert tree_state(repo) == before
    assert git(copy.main, "rev-parse", "stash@{0}").strip() == commit


def _restore_without_comparing(round_trip) -> Copy:
    # `--show-stash` counts entries of the reflog, which the copy has again.
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(round_trip.__globals__, "status", lambda repo: "")
        return round_trip()


# Staged content.


def test_staged_content_of_every_kind(repo: Path, linked: Path, round_trip) -> None:
    git(repo, "add", "-A")
    for name in ("moved", "chmod", "gone", "gone-staged", "still-there", "s p\n\"ä'"):
        write(repo / name, f"content of {name}\n" * 5)
    write(repo / "was-directory" / "x", "x")
    write(repo / "was-file", "x")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more")

    write(repo / "a.txt", "staged\n")
    git(repo, "add", "a.txt")
    write(repo / "a.txt", "on disk\n")
    git(repo, "mv", "moved", "renamed")
    git(repo, "update-index", "--chmod=+x", "chmod")
    (repo / "gone").unlink()
    git(repo, "rm", "-q", "gone-staged")
    git(repo, "rm", "-q", "--cached", "still-there")
    write(repo / "s p\n\"ä'", "staged")
    git(repo, "add", "-A", "s p\n\"ä'")
    write(repo / "empty", "")
    write(repo / "staged-and-deleted", "only in the index")
    git(repo, "add", "empty", "staged-and-deleted")
    (repo / "staged-and-deleted").unlink()
    git(repo, "rm", "-q", "-r", "--cached", "was-directory", "was-file")
    shutil.rmtree(repo / "was-directory")
    (repo / "was-file").unlink()
    write(repo / "was-directory", "a file now")
    write(repo / "was-file" / "x", "in a directory now")
    git(repo, "add", "was-directory", "was-file")
    write(repo / ":(top)intended", "later")
    write(repo / "intended.sh", "later").chmod(0o755)
    git(repo, "--literal-pathspecs", "add", "-N", ":(top)intended", "intended.sh")
    git(repo, "rm", "-q", "--cached", "b.txt")
    git(repo, "add", "-N", "b.txt")
    write(repo / "intended-and-gone", "")
    git(repo, "add", "-N", "intended-and-gone")
    (repo / "intended-and-gone").unlink()

    # The linked worktree has other changes.
    write(linked / "a.txt", "staged there\n")
    git(linked, "add", "a.txt")
    write(linked / "a.txt", "a\n")
    shutil.rmtree(linked / "d")

    copy = round_trip()

    assert git(copy.main, "show", ":a.txt") == "staged\n"
    assert (copy.main / "a.txt").read_text() == "on disk\n"
    assert git(copy.main, "show", ":staged-and-deleted") == "only in the index"
    assert not (copy.main / "gone").exists()
    assert (copy.main / "still-there").exists()
    assert git(copy.linked, "show", ":a.txt") == "staged there\n"
    assert not (copy.linked / "d" / "e.txt").exists()


def test_staged_files_without_any_commit(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "new", {})
    write(repo / "a.txt", "staged")
    git(repo, "add", "a.txt")
    write(repo / "a.txt", "on disk")
    git(repo, "tag", "blob", git(repo, "rev-parse", ":a.txt").strip())
    git(repo, "tag", "-d", "blob")

    run = backups.run(repo)

    assert run.code == 0
    assert backups.verify(run.archive).code == 0
    assert backups.restore(run.archive, tmp_path / "new").code == 0
    unpacked = run.unpack(tmp_path / "unpacked")
    for copy in (tmp_path / "new" / "new", unpacked.follow_instructions()):
        assert status(copy) == status(repo)
        assert git(copy, "show", ":a.txt") == "staged"


def test_index_flags_and_deleted_files(repo: Path, linked: Path, round_trip) -> None:
    write(repo / "f.txt", "f")
    git(repo, "add", "f.txt")
    git(repo, "update-index", "--skip-worktree", "a.txt", "b.txt")
    git(repo, "update-index", "--assume-unchanged", "c.txt", "b.txt", "d/e.txt")
    write(repo / "a.txt", "local config")
    (repo / "d" / "e.txt").unlink()
    git(linked, "update-index", "--assume-unchanged", "a.txt")

    copy = round_trip()

    assert (copy.main / "a.txt").read_text() == "local config"
    assert not (copy.main / "d" / "e.txt").exists()


@pytest.mark.parametrize("where", ["main", "linked"])
def test_sparse_checkout(where: str, repo: Path, linked: Path, round_trip) -> None:
    write(repo / "f" / "g.txt", "g")
    git(repo, "add", "f")
    git(repo, "commit", "-q", "-m", "more")
    git(linked, "merge", "-q", "main")
    sparse = repo if where == "main" else linked
    git(sparse, "sparse-checkout", "set", "--sparse-index", "f")
    assert not (sparse / "d").exists()

    copy = round_trip()

    restored = copy.main if where == "main" else copy.linked
    assert not (restored / "d").exists()
    assert git(restored, "sparse-checkout", "list") == "f\n"
    assert not (copy.root / "api-not-in-effect").exists()
    git(restored, "sparse-checkout", "disable")
    assert (restored / "d" / "e.txt").read_text() == "e\n"


def test_sparse_worktree_of_a_bare_repository(
    repo: Path, home: Path, tmp_path: Path, backups: Backups
) -> None:
    bare = home / "api.git"
    git(home, "clone", "-q", "--bare", str(repo), str(bare))
    for name in ("one", "two"):
        git(bare, "worktree", "add", "-q", str(home / name))
    git(home / "one", "sparse-checkout", "set", "nothing")

    outcome = backups.restore(backups.run(bare).archive, tmp_path / "new")

    assert outcome.code == 0
    for name in ("one", "two"):
        assert status(tmp_path / "new" / name) == status(home / name)
        assert flags(tmp_path / "new" / name) == flags(home / name)
    assert git(tmp_path / "new/api.git", "rev-parse", "--is-bare-repository") == (
        "true\n"
    )


def test_submodule_entries(repo: Path, round_trip) -> None:
    commit = git(repo, "rev-parse", "HEAD").strip()
    for name in ("there", "gone"):
        entry = f"160000,{commit},{name}"
        git(repo, "update-index", "--add", "--cacheinfo", entry)
    (repo / "there").mkdir()

    copy = round_trip()

    assert (copy.main / "there").is_dir()
    assert not (copy.main / "gone").exists()
