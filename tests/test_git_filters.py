"""Projects whose files go through a git filter, such as those of Git LFS.

The filters here are stand-ins that leave a trace, because neither Git LFS nor git-crypt
may be there.
"""

import os
import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

# Long before git writes an index, so git needn't compare contents.
LONG_AGO = 1_600_000_000


def set_old_times(repo: Path) -> None:
    for path in repo.rglob("*"):
        if ".git" not in path.parts and path.is_file():
            os.utime(path, (LONG_AGO, LONG_AGO))
    git(repo, "add", "--renormalize", ".")


class Filter:
    """A filter in a repository's config that turns content into upper case."""

    def __init__(self, repo: Path, trace: Path, name: str) -> None:
        self.trace = trace
        self.name = name
        for direction, letters in (("clean", "a-z A-Z"), ("smudge", "A-Z a-z")):
            program = f"echo {direction} >>'{trace}'; tr {letters}"
            git(repo, "config", f"filter.{name}.{direction}", program)
        git(repo, "config", f"filter.{name}.required", "true")

    def forget(self) -> None:
        self.trace.unlink(missing_ok=True)

    @property
    def ran(self) -> bool:
        return self.trace.exists()


@pytest.fixture
def repo(home: Path) -> Path:
    return make_repo(home / "repo", {"a.txt": "a"})


@pytest.fixture
def upper(repo: Path, tmp_path: Path) -> Filter:
    """A filter that `*.up` files go through, with one small and one large file."""
    upper = Filter(repo, tmp_path / "trace", "upper")
    write(repo / ".gitattributes", "*.up filter=upper\n*.txt filter=unknown\n")
    write(repo / "small.up", "secret")
    write(repo / "d" / "large.up", b"\0" * 20_000 + b"abc")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "filtered")
    set_old_times(repo)
    assert git(repo, "show", "HEAD:small.up") == "SECRET"
    upper.forget()
    return upper


def status(repo: Path) -> str:
    return git(repo, "status", "--porcelain")


def test_clean_filtered_files_are_saved_as_they_are_on_disk(
    repo: Path, upper: Filter, tmp_path: Path, backups: Backups
) -> None:
    before = tree_state(repo)

    run = backups.run(repo)

    assert (run.code, run.err) == (0, "")
    assert not upper.ran
    assert tree_state(repo) == before
    unpacked = run.unpack(tmp_path / "unpacked")
    layers = {path: file["layer"] for path, file in unpacked.files.items()}
    assert layers == {
        "main/small.up": "small-private",
        "main/d/large.up": "everything-else",
    }
    assert unpacked.problems == []

    assert backups.verify(run.archive).code == 0
    outcome = backups.restore(run.archive, tmp_path / "new")
    assert outcome.code == 0
    copy = tmp_path / "new" / "repo"
    assert (copy / "small.up").read_text() == "secret"
    assert (copy / "d" / "large.up").read_bytes()[-3:] == b"abc"
    assert status(copy) == ""
    assert not upper.ran


class LargeFiles(Filter):
    """A stand-in for Git LFS, which stores a checksum in place of the content.

    Like the real one, it writes each object into the git directory.
    """

    def __init__(self, repo: Path, trace: Path) -> None:
        super().__init__(repo, trace, "lfs")
        git(repo, "config", "--unset", "filter.lfs.smudge")
        script = write(
            trace.with_name("clean.sh"),
            f"echo clean >>'{trace}'\n"
            "mkdir -p .git/lfs && cat >.git/lfs/new\n"
            "echo version https://git-lfs.github.com/spec/v1\n"
            'sum=$(sha256sum .git/lfs/new); echo "oid sha256:${sum%% *}"\n'
            "echo size $(wc -c <.git/lfs/new)\n"
            "sum=${sum%% *}; rest=${sum#??}\n"
            "place=.git/lfs/objects/${sum%$rest}/${rest%${rest#??}}\n"
            "mkdir -p $place && mv .git/lfs/new $place/$sum\n",
        )
        git(repo, "config", "filter.lfs.clean", f"sh '{script}'")


@pytest.fixture
def lfs(repo: Path, tmp_path: Path) -> LargeFiles:
    lfs = LargeFiles(repo, tmp_path / "trace")
    write(repo / ".gitattributes", "*.bin filter=lfs diff=lfs merge=lfs -text\n")
    write(repo / "one.bin", b"\0one")
    write(repo / "two.bin", b"\0two")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "large files")
    set_old_times(repo)
    assert "oid sha256:" in git(repo, "show", "HEAD:one.bin")
    lfs.forget()
    return lfs


def test_changes_behind_git_lfs_are_found_without_running_it(
    repo: Path, lfs: LargeFiles, tmp_path: Path, backups: Backups, preview
) -> None:
    write(repo / "two.bin", b"\0new")  # Has the size of the old one.
    os.utime(repo / "one.bin")
    git(repo, "update-index", "--skip-worktree", "one.bin")
    before = tree_state(repo)

    assert preview(repo).layer("unsaved") == ("1", "4 B")
    assert preview(repo).layer("small-private") == ("1", "4 B")
    run = backups.run(repo)

    assert (run.code, tree_state(repo), lfs.ran) == (0, before, False)
    files = run.unpack(tmp_path / "unpacked").files
    assert files["main/two.bin"]["layer"] == "unsaved"
    assert files["main/one.bin"]["layer"] == "small-private"
    assert backups.restore(run.archive, tmp_path / "new").code == 0
    assert status(tmp_path / "new" / "repo") == " M two.bin\n"


def test_possible_changes_behind_another_filter_count_as_unsaved(
    repo: Path, upper: Filter, tmp_path: Path, backups: Backups
) -> None:
    os.utime(repo / "small.up")
    git(repo, "update-index", "--assume-unchanged", "d/large.up")

    run = backups.run(repo, "--through", "unsaved")

    assert (run.code, upper.ran) == (0, False)
    files = run.unpack(tmp_path / "unpacked").files
    assert {path: file["reason"] for path, file in files.items()} == {
        "main/small.up": "tracked, and possibly modified behind a git filter",
        "main/d/large.up": "tracked, and possibly modified behind a git filter",
    }


def test_filter_that_talks_to_git_for_many_files(
    repo: Path, upper: Filter, backups: Backups
) -> None:
    git(repo, "config", "filter.upper.process", f"touch '{upper.trace}'; false")
    git(repo, "config", "filter.a=b.c.process", f"touch '{upper.trace}'; false")
    write(repo / ".gitattributes", "*.up filter=upper\n*.txt filter=a=b.c\n")
    for name in ("a.txt", "small.up"):
        os.utime(repo / name)
    git(repo, "update-index", "--skip-worktree", "d/large.up")
    before = tree_state(repo)

    assert backups.run(repo).code == 0
    assert (tree_state(repo), upper.ran) == (before, False)


def test_filtered_files_that_a_cut_off_leaves_out(
    repo: Path, upper: Filter, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "worktree", "add", "-q", str(repo.parent / "linked"))
    set_old_times(repo.parent / "linked")

    run = backups.run(repo, "--through", "small-private")

    unpacked = run.unpack(tmp_path / "unpacked")
    assert "main/small.up" in unpacked.files
    left_out = unpacked.not_included
    assert "    main/d/  (files: 1, 19.5 KB)" in left_out
    assert "    worktrees/linked/d/  (files: 1, 19.5 KB)" in left_out
    assert backups.restore(run.archive, tmp_path / "new").code == 0
    copy = tmp_path / "new" / "repo"
    assert (copy / "d" / "large.up").read_bytes()[-3:] == b"ABC"
    assert status(copy) == ""


def test_rules_and_built_in_ignores_for_filtered_files(
    repo: Path, upper: Filter, tmp_path: Path, backups: Backups
) -> None:
    for name in ("node_modules/kept.up", "data/gone.up", "data/moved.up"):
        write(repo / name, "text")
    write(repo / ".private-sync-rules", "never data/\nextras moved.up\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more")
    set_old_times(repo)

    unpacked = backups.run(repo).unpack(tmp_path / "unpacked")

    # Its name says that it can be made again, but someone chose to track it.
    assert unpacked.files["main/node_modules/kept.up"]["layer"] == "small-private"
    assert unpacked.files["main/data/moved.up"]["layer"] == "extras"
    assert "main/data/gone.up" not in unpacked.files
    assert "main/data/  (line 1" in unpacked.not_included


def test_filtered_files_restored_by_hand(
    repo: Path, upper: Filter, home: Path, tmp_path: Path, backups: Backups
) -> None:
    git(repo, "worktree", "add", "-q", str(repo.parent / "linked"))
    set_old_times(repo.parent / "linked")
    run = backups.run(repo, "--through", "small-private")
    unpacked = run.unpack(tmp_path / "unpacked")
    upper.forget()
    # The filter is set up for the user, but doesn't work at the moment.
    program = f"touch '{upper.trace}'; false"
    settings = f'[filter "upper"]\n\tprocess = {program}\n\trequired = true\n'
    write(home / ".gitconfig", settings)

    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("GIT_CONFIG_GLOBAL")
        copy = unpacked.follow_instructions()

    assert not upper.ran
    linked = copy.parent / "restored-worktrees" / "linked"
    for place in (copy, linked):
        assert (place / "small.up").read_text() == "secret"
        assert (place / "d" / "large.up").read_bytes()[-3:] == b"ABC"
        assert status(place) == ""
