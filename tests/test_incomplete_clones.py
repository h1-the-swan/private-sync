"""Shallow and partial clones, which lack some of their history."""

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, stand_in_program, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

KINDS = {
    "shallow": ["--depth=2"],
    "no blobs": ["--filter=blob:none"],
    "no trees": ["--filter=tree:0"],
    "shallow, no blobs": ["--depth=2", "--filter=blob:none"],
}


class Remote:
    """A remote repository that leaves a trace whenever git contacts it."""

    def __init__(self, directory: Path) -> None:
        self.path = make_repo(directory / "remote", {})
        self.trace = directory / "contacted"
        self._program = write(
            directory / "upload-pack",
            f"#!/bin/sh\necho contacted >>'{self.trace}'\n"
            'exec git-upload-pack "$@"\n',
        )
        self._program.chmod(0o755)
        git(self.path, "config", "uploadpack.allowFilter", "true")
        git(self.path, "config", "uploadpack.allowAnySHA1InWant", "true")
        for number in range(1, 6):
            write(self.path / "changing.txt", f"version {number}\n" * 50)
            write(self.path / f"{number}.txt", f"{number}\n")
            git(self.path, "add", "-A")
            git(self.path, "commit", "-q", "-m", f"commit {number}")

    def clone(self, place: Path, *options: str) -> Path:
        command = ["clone", "-q", "--upload-pack", str(self._program), *options]
        git(place.parent, *command, self.path.as_uri(), str(place))
        # git has used it for the clone, and doesn't note it down.
        git(place, "config", "remote.origin.uploadpack", str(self._program))
        self.trace.unlink()
        return place

    @property
    def was_contacted(self) -> bool:
        return self.trace.exists()


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    return Remote(tmp_path)


@pytest.fixture
def clone(home: Path, remote: Remote) -> Callable[..., Path]:
    def make(*options: str) -> Path:
        return remote.clone(home / "repo", *options)

    return make


def status(repo: Path) -> str:
    return git(repo, "status", "--porcelain=v2", "--branch", "--no-renames")


@pytest.mark.parametrize("options", KINDS.values(), ids=KINDS)
def test_incomplete_clone_round_trip(
    options: list[str],
    clone: Callable[..., Path],
    remote: Remote,
    tmp_path: Path,
    backups: Backups,
    preview,
) -> None:
    repo = clone(*options)
    write(repo / "own.txt", "own")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "own")
    git(repo, "tag", "-a", "-m", "mark", "mark")
    write(repo / "own.txt", "changed")
    write(repo / "new.txt", "new")
    before = tree_state(repo)

    assert preview(repo).code == 0
    assert main(["explain", str(repo / "own.txt")]) == 0
    run = backups.run(repo)

    assert (run.code, run.err) == (0, "")
    assert not remote.was_contacted
    assert tree_state(repo) == before
    assert backups.verify(run.archive).code == 0
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 0, outcome.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert set(unpacked.files) == {"main/own.txt", "main/new.txt"}
    by_hand = unpacked.follow_instructions()
    for copy in (tmp_path / "new" / "repo", by_hand):
        refs = "for-each-ref", "--format=%(objectname) %(refname)"
        assert git(copy, *refs) == git(repo, *refs)
        assert git(copy, "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD")
        assert git(copy, "log", "--format=%H") == git(repo, "log", "--format=%H")
        assert git(copy, "status", "--porcelain") == " M own.txt\n?? new.txt\n"
        assert git(copy, "fsck", "--no-dangling") == ""
    assert status(tmp_path / "new" / "repo") == status(repo)
    assert not remote.was_contacted

    # The rest of the history is still only on the remote, and git can get it.
    copy = tmp_path / "new" / "repo"
    shallow = "--depth=2" in options
    git(copy, "fetch", "-q", *(["--unshallow"] if shallow else []))
    assert git(copy, "show", "HEAD~5:changing.txt") == "version 1\n" * 50


@pytest.fixture(params=["this git", "git without GIT_NO_LAZY_FETCH"])
def any_git(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Older versions of git know only a variable that blocks whole protocols."""
    if request.param != "this git":
        code = "os.environ.pop('GIT_NO_LAZY_FETCH', None); os.execv(REAL, sys.argv)"
        stand_in_program("git", code, tmp_path, monkeypatch)


@pytest.mark.usefixtures("any_git")
def test_files_whose_content_only_the_remote_has(
    clone: Callable[..., Path],
    remote: Remote,
    tmp_path: Path,
    backups: Backups,
    preview,
) -> None:
    repo = clone("--filter=blob:none")
    git(repo, "update-ref", "HEAD", "HEAD~2")
    git(repo, "read-tree", "HEAD")
    git(repo, "update-index", "--add", "--cacheinfo", "100644", *_blob(remote, 4))
    write(repo / "changing.txt", "version 3\n" * 50)
    git(repo, "status")  # Notes down that the files are the same as in the commit.
    remote.trace.unlink(missing_ok=True)
    before = tree_state(repo)

    counted = preview(repo)
    run = backups.run(repo)

    assert run.code == 0, run.out
    assert tree_state(repo) == before
    files = run.unpack(tmp_path / "unpacked").files
    assert files["main/changing.txt"]["layer"] == "small-private"
    assert files["main/changing.txt"]["reason"] == (
        "tracked and unchanged, but only a remote has it, under 16 KB"
    )
    assert counted.layer("small-private") == ("1", "500 B")
    assert backups.verify(run.archive).code == 0
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 0, outcome.out
    assert status(tmp_path / "new" / "repo") == status(repo)

    left_out = backups.run(repo, "--through", "history")
    outcome = backups.restore(left_out.archive, tmp_path / "newer")
    assert outcome.code == 1
    assert "only its remote has their content: changing.txt." in outcome.out
    assert not remote.was_contacted
    git(tmp_path / "newer" / "repo", "restore", "changing.txt")
    restored = tmp_path / "newer" / "repo" / "changing.txt"
    assert restored.read_text() == "version 3\n" * 50


def _blob(remote: Remote, number: int) -> tuple[str, str]:
    """The id of an old version of a file, and a path to stage it for."""
    name = f"HEAD~{5 - number}:changing.txt"
    return git(remote.path, "rev-parse", name).strip(), "old.txt"


def test_clone_that_borrows_objects(
    home: Path, remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    """The objects are in two other repositories, one of them borrowed from another."""
    lender = remote.clone(home / 'le"nd\nér')
    git(lender, "repack", "-a", "-d")
    write(remote.path / "6.txt", "6\n")
    git(remote.path, "add", "-A")
    git(remote.path, "commit", "-q", "-m", "commit 6")
    middle = home / "middle"
    git(home, "clone", "-q", "--reference", str(lender), str(remote.path), str(middle))
    repo = remote.clone(home / "repo", "--depth=3", "--reference", str(middle))
    write(repo / ".git" / "shallow", git(repo, "rev-parse", "HEAD~2"))
    alternates = repo / ".git" / "objects" / "info" / "alternates"
    assert alternates.read_text() == f"{middle}/.git/objects\n"

    run = backups.run(repo)
    unpacked = run.unpack(tmp_path / "unpacked")
    assert backups.verify(run.archive).code == 0
    assert backups.restore(run.archive, tmp_path / "new").code == 0

    for path in (lender, middle, remote.path):
        path.rename(path.with_name("moved " + path.name[:2]))
    for copy in (tmp_path / "new" / "repo", unpacked.follow_instructions()):
        assert git(copy, "log", "--format=%s") == "commit 6\ncommit 5\ncommit 4\n"
        assert git(copy, "fsck", "--no-dangling") == ""
        assert not (copy / ".git" / "objects" / "info" / "alternates").exists()


def test_everything_at_once(
    clone: Callable[..., Path], remote: Remote, tmp_path: Path, backups: Backups
) -> None:
    repo = clone("--depth=2", "--filter=blob:none", "--no-single-branch")
    linked = repo.parent / "linked"
    git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
    write(repo / "changing.txt", "main\n")
    git(repo, "commit", "-q", "-a", "-m", "main")
    write(linked / "changing.txt", "side\n")
    git(linked, "commit", "-q", "-a", "-m", "side")
    for number in (1, 2):
        write(repo / "1.txt", f"stash {number}\n")
        git(repo, "stash", "push", "-q", "-m", f"stash {number}")
    write(repo / "2.txt", "staged\n")
    git(repo, "add", "2.txt")
    write(repo / "2.txt", "on disk\n")
    write(linked / "staged.txt", "staged\n")
    git(linked, "add", "staged.txt")
    write(repo / "3.txt", "staged\n")
    git(repo, "add", "3.txt")
    merge = ["git", "-C", str(repo), "merge", "-q", "side"]
    git(repo, "stash", "push", "-q", "-m", "stash 3")
    assert subprocess.run(merge, capture_output=True).returncode == 1
    write(repo / "4.txt", "staged during the merge\n")
    git(repo, "add", "4.txt")
    remote.trace.unlink(missing_ok=True)
    before = tree_state(repo), tree_state(linked)

    run = backups.run(repo)

    assert run.code == 0, run.out
    assert (tree_state(repo), tree_state(linked)) == before
    assert backups.verify(run.archive).code == 0
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 0, outcome.out
    unpacked = run.unpack(tmp_path / "unpacked")
    by_hand = unpacked.follow_instructions()
    copies = [
        (tmp_path / "new" / "repo", tmp_path / "new" / "linked"),
        (by_hand, by_hand.parent / "restored-worktrees" / "linked"),
    ]
    for main_copy, linked_copy in copies:
        changes = ["status", "--porcelain=v2", "--no-renames"]
        assert git(main_copy, *changes) == git(repo, *changes)
        assert git(linked_copy, *changes) == git(linked, *changes)
        assert git(main_copy, "stash", "list") == git(repo, "stash", "list")
        assert git(main_copy, "show", ":4.txt") == "staged during the merge\n"
        assert (main_copy / ".git" / "MERGE_HEAD").exists()
        git(main_copy, "fsck", "--no-dangling")
    assert "UU" in git(repo, "status", "--porcelain")
    assert not remote.was_contacted


@pytest.mark.parametrize("options", KINDS.values(), ids=KINDS)
def test_compare_an_incomplete_clone(
    options: list[str],
    clone: Callable[..., Path],
    remote: Remote,
    home: Path,
    backups: Backups,
) -> None:
    repo = clone(*options)
    key = ("--key", str(backups.key_file))
    complete = remote.clone(home / "complete")
    incomplete = remote.clone(home / "incomplete", *options)
    before = tree_state(home / "complete"), tree_state(home / "incomplete")
    archive = backups.run(repo).archive

    for here in (complete, incomplete):
        outcome = backups.outcome("compare", str(archive), str(here), *key)
        assert outcome.code == 0
        assert "Nothing that is compared is missing or different" in outcome.out

    git(repo, "reset", "-q", "--soft", "HEAD~1")
    git(repo, "commit", "-q", "-m", "own")
    write(repo / "a.txt", "staged")
    git(repo, "add", "a.txt")
    (repo / "a.txt").unlink()
    archive = backups.run(repo).archive
    remote.trace.unlink(missing_ok=True)

    for here in (complete, incomplete):
        outcome = backups.outcome("compare", str(archive), str(here), *key)
        assert outcome.code == 0
        missing = outcome.section("Commits that are missing")
        assert missing[0] == "main: 1 commit"
        assert missing[1].endswith(" own")
        assert outcome.section("Staged content") == ["main/a.txt"]
    assert not remote.was_contacted
    assert (tree_state(complete), tree_state(incomplete)) == before
