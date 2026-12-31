"""Compare an Archive from one machine with the same Project on another."""

import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from backup_helpers import Backups, Outcome
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

COMMITS = "Commits that are missing here"
UNSAVED = "Unsaved edits that are missing or different here"
PRIVATE = "Private files that are missing or different here"
NOTHING = "Nothing that is compared is missing or different here."


def commit(repo: Path, message: str, **files: str) -> str:
    for name, content in files.items():
        write(repo / f"{name}.txt", content)
        git(repo, "add", f"{name}.txt")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def clone(upstream: Path, place: Path) -> Path:
    place.parent.mkdir(parents=True, exist_ok=True)
    git(upstream, "clone", "-q", str(upstream), str(place))
    return place


@pytest.fixture
def upstream(tmp_path: Path) -> Path:
    files = {".gitignore": ".env\n*.bin\n", "a.txt": "a", "b.txt": "b", "run.sh": "x"}
    repo = make_repo(tmp_path / "upstream", files)
    git(repo, "config", "receive.denyCurrentBranch", "ignore")
    return repo


@pytest.fixture
def there(home: Path, upstream: Path) -> Path:
    """The Project on the machine that makes the Archive."""
    return clone(upstream, home / "there" / "api")


@pytest.fixture
def here(home: Path, upstream: Path) -> Path:
    """The same Project on this machine, with another name in another place."""
    return clone(upstream, home / "here" / "deep" / "my api")


Compare = Callable[..., Outcome]


@pytest.fixture
def compare(there: Path, here: Path, backups: Backups) -> Compare:
    """Back up `there`, compare it with `here`, and check that nothing has changed."""

    def run(*options: str, project: Path | None = None) -> Outcome:
        backup = backups.run(there, *options)
        assert backup.code != 2, backup.err
        return check(backup.archive, project or here)

    def check(archive: Path, project: Path) -> Outcome:
        before = tree_state(here.parent), tree_state(archive.parent)
        key = ("--key", str(backups.key_file))
        outcome = backups.outcome("compare", str(archive), str(project), *key)
        assert (tree_state(here.parent), tree_state(archive.parent)) == before
        assert backups.leftovers() == []
        return outcome

    run.archive = check
    return run


def names(lines: list[str]) -> list[str]:
    """The paths that a section of files lists."""
    return [line.partition(": ")[0] for line in lines if not line.startswith(" ")]


def test_nothing_is_missing(there: Path, here: Path, compare: Compare) -> None:
    # What only this machine has isn't listed.
    commit(here, "only here", mine="mine")
    write(here / "new.txt", "new")
    write(here / ".env", "TOKEN=1")

    outcome = compare()

    assert outcome.code == 0
    assert f"Compared with: {here}\n" in outcome.out
    assert f"Project: {there}, saved " in outcome.out
    assert NOTHING in outcome.out
    assert "only here" not in outcome.out
    assert "private-sync restore" not in outcome.out


# Commits.


def test_branches_with_commits_that_are_missing(
    there: Path, here: Path, compare: Compare
) -> None:
    git(there, "checkout", "-q", "-b", "feature")
    for number in range(5):
        commit(there, f"change {number}")
    git(there, "tag", "-a", "v1", "-m", "version", "HEAD~3")
    git(there, "checkout", "-q", "main")
    commit(there, "on main")
    # This one has no commits of its own.
    git(there, "branch", "same", "origin/main")

    outcome = compare()

    assert outcome.code == 0
    lines = outcome.section(re.escape(f"{COMMITS} (6 in all)"))
    assert sorted(names(lines)) == ["feature", "main", "tag v1"]
    start = lines.index("feature: 5 commits")
    subjects = [line.split(" ", 3)[-1] for line in lines[start + 1 : start + 5]]
    assert subjects == ["change 4", "change 3", "change 2", "2 more"]
    assert "tag v1: 2 commits" in lines
    assert "main: 1 commit" in lines


def test_commits_that_are_here_under_another_name(
    there: Path, here: Path, upstream: Path, compare: Compare
) -> None:
    # Merged here, on a detached HEAD, on another branch, and stashed.
    for name in ("merged", "detached", "renamed", "fetched"):
        git(there, "checkout", "-q", "-b", name, "origin/main")
        commit(there, name, **{name: name})
        git(here, "fetch", "-q", str(there), name)
        if name == "merged":
            git(here, "merge", "-q", "--no-ff", "-m", "merge", "FETCH_HEAD")
        elif name == "detached":
            linked = here.parent / "linked"
            git(here, "worktree", "add", "-q", "--detach", str(linked), "FETCH_HEAD")
        elif name == "renamed":
            git(here, "branch", "other-name", "FETCH_HEAD")
        else:
            git(here, "update-ref", "refs/from/there", "FETCH_HEAD")

    assert NOTHING in compare().out


def test_commits_that_only_a_reflog_has_are_missing(
    there: Path, here: Path, compare: Compare
) -> None:
    commit(there, "was here once")
    git(here, "pull", "-q", str(there), "main")
    git(here, "reset", "-q", "--hard", "HEAD~1")

    assert "main: 1 commit" in compare().section(COMMITS)


def test_rebased_branch(
    there: Path, here: Path, upstream: Path, compare: Compare
) -> None:
    commit(there, "work", work="work")
    git(here, "pull", "-q", str(there), "main")
    git(here, "commit", "-q", "--amend", "-m", "work, reworded")

    lines = compare().section(COMMITS)

    assert lines[0] == "main: 1 commit"
    assert lines[1].endswith(" work")


def test_commits_that_were_on_a_remote(
    there: Path, upstream: Path, compare: Compare
) -> None:
    commit(there, "pushed")
    git(there, "push", "-q", "origin", "main")
    commit(upstream, "of a colleague")
    git(there, "fetch", "-q")
    git(there, "branch", "all-pushed")
    commit(there, "not pushed")

    outcome = compare()

    lines = outcome.section(COMMITS)
    assert "main: 2 commits, 1 of them on a remote when the Archive was made" in lines
    assert "all-pushed: 1 commit, on a remote when the Archive was made" in lines
    assert "that only remote-tracking branches had: 1. `git fetch`" in outcome.out


def test_detached_heads_and_stashes(there: Path, here: Path, compare: Compare) -> None:
    linked = there.parent / "linked"
    git(there, "worktree", "add", "-q", "--detach", str(linked))
    commit(linked, "detached work")
    for number in range(3):
        write(there / "a.txt", f"stash {number}")
        git(there, "stash", "push", "-q", "-m", f"idea {number}")
    # One of them is here too, though not the newest.
    shared = git(there, "rev-parse", "stash@{1}").strip()
    git(here, "fetch", "-q", str(there), "refs/stash:refs/tmp")
    git(here, "fetch", "-q", str(there), shared)
    git(here, "stash", "store", "-m", "shared", shared)
    git(here, "update-ref", "-d", "refs/tmp")
    write(here / "a.txt", "stashed here")
    git(here, "stash", "push", "-q", "-m", "mine")

    outcome = compare()

    assert "HEAD of worktree linked: 1 commit" in outcome.section(COMMITS)
    stashes = outcome.section("Stashes that are missing here")
    assert [re.sub(r"\d{4}-\d\d-\d\d", "DATE", line) for line in stashes] == [
        "stash@{0}: DATE On main: idea 2",
        "stash@{2}: DATE On main: idea 0",
    ]


def test_commits_of_an_unfinished_rebase(
    there: Path, here: Path, compare: Compare
) -> None:
    before = commit(there, "before the reset")
    git(there, "reset", "-q", "--hard", "HEAD~1")
    assert before in git(there, "rev-parse", "ORIG_HEAD")

    lines = compare().section(COMMITS)

    assert lines[0].endswith(" in the main checkout: 1 commit")
    assert lines[1].endswith(" before the reset")


def test_no_common_commit(
    there: Path, here: Path, tmp_path: Path, compare: Compare
) -> None:
    other = make_repo(here.parent / "other", {"x.txt": "x"})

    outcome = compare(project=other)

    assert outcome.code == 0
    assert "No commit in the Archive is here." in outcome.out
    assert "different Project" in outcome.out
    assert "main: 1 commit, on a remote when the Archive was made" in outcome.out
    for project in (
        make_repo(here.parent / "empty", {}),
        write(here.parent / "plain" / "x.txt", "x").parent,
    ):
        outcome = compare(project=project)
        assert outcome.code == 0
        assert len(outcome.section(COMMITS)) == 2
        is_plain = "There is no git repository here" in outcome.out
        assert is_plain is (project.name == "plain")


def test_other_object_format(there: Path, here: Path, compare: Compare) -> None:
    other = here.parent / "sha256"
    git(here, "init", "-q", "--object-format=sha256", str(other))
    commit(other, "first")

    assert "main: 1 commit" in compare(project=other).out


def test_archive_without_history(
    there: Path, here: Path, compare: Compare, backups: Backups
) -> None:
    new = commit(there, "new")
    git(there, "tag", "old", "origin/main")
    write(there / "a.txt", "edited")

    outcome = compare("--through", "unsaved")

    assert outcome.code == 0
    assert "made without its git history" in outcome.out
    assert outcome.section(COMMITS) == []
    assert outcome.section("At commits that aren't here") == [f"main: {new}"]
    assert names(outcome.section(UNSAVED)) == ["main/a.txt"]
    assert "different Project" not in outcome.out
    other = make_repo(here.parent / "other", {"x.txt": "x"})
    outcome = compare("--through", "unsaved", project=other)
    assert "None of the commits that the Archive names is here." in outcome.out


def test_archive_without_commits(
    home: Path, here: Path, backups: Backups, compare: Compare
) -> None:
    empty = make_repo(home / "there" / "empty", {})
    write(empty / "a.txt", "staged")
    git(empty, "add", "a.txt")
    write(empty / "a.txt", "edited")

    outcome = compare.archive(backups.run(empty).archive, here)

    assert outcome.code == 0
    assert outcome.section(COMMITS) == []
    assert outcome.section("Staged content") == ["main/a.txt"]
    assert names(outcome.section(UNSAVED)) == ["main/a.txt"]


def test_refs_that_lead_to_no_commit(there: Path, here: Path, compare: Compare) -> None:
    git(there, "tag", "tree", "HEAD^{tree}")
    git(there, "tag", "-a", "blob", "-m", "a file", "HEAD:a.txt")

    assert NOTHING in compare().out


def test_bare_repositories(
    home: Path, there: Path, here: Path, backups: Backups, compare: Compare
) -> None:
    write(there / "a.txt", "edited")
    commit(there, "new")
    bare = here.parent / "bare.git"
    git(here, "clone", "-q", "--bare", str(here), str(bare))

    outcome = compare(project=bare)

    assert outcome.section("Checkouts that aren't here") == ["main"]
    assert names(outcome.section(UNSAVED)) == ["main/a.txt"]
    assert "main: 1 commit" in outcome.section(COMMITS)

    git(bare, "worktree", "add", "-q", str(here.parent / "work"), "main")
    write(here.parent / "work" / "new.txt", "new")
    outcome = compare.archive(backups.run(bare).archive, here)
    assert names(outcome.section(UNSAVED)) == ["worktrees/work/new.txt"]
    assert outcome.section(COMMITS) == []


def test_sparse_checkout_here(there: Path, here: Path, compare: Compare) -> None:
    write(there / "staged.txt", "staged")
    git(there, "add", "staged.txt")
    write(there / "staged.txt", "later")
    commit(here, "directories")
    write(here / "in" / "x.txt", "x")
    write(here / "out" / "y.txt", "y")
    git(here, "add", "-A")
    git(here, "commit", "-q", "-m", "directories")
    git(here, "sparse-checkout", "set", "--cone", "--sparse-index", "in")

    # `compare` makes sure that git writes no objects to read such an index.
    assert compare().section("Staged content") == ["main/staged.txt"]


def test_shallow_clone_here(
    there: Path, here: Path, upstream: Path, compare: Compare
) -> None:
    for number in range(3):
        commit(upstream, f"old {number}")
    git(there, "pull", "-q")
    commit(there, "new")
    shallow = here.parent / "shallow"
    git(here, "clone", "-q", "--depth=1", f"file://{upstream}", str(shallow))
    commit(shallow, "mine")

    outcome = compare(project=shallow)

    assert outcome.code == 0
    assert "shallow clone" in outcome.out
    assert "main: 1 commit" in outcome.section(COMMITS)


def test_partial_clone_here(
    there: Path, here: Path, upstream: Path, compare: Compare
) -> None:
    git(upstream, "config", "uploadpack.allowFilter", "true")
    commit(upstream, "more", a="changed")
    write(there / "a.txt", "edited")
    commit(there, "new", work="work")
    partial = here.parent / "partial"
    url = f"file://{upstream}"
    git(here, "clone", "-q", "--filter=blob:none", "--no-checkout", url, str(partial))

    outcome = compare(project=partial)

    assert outcome.code == 0
    assert "main: 1 commit" in outcome.section(COMMITS)
    assert names(outcome.section(UNSAVED)) == ["main/a.txt"]


def test_staged_content(there: Path, here: Path, compare: Compare) -> None:
    for name in ("lost", "here", "staged_here", "committed", "old", "same"):
        write(there / f"{name}.txt", f"staged as {name}")
        git(there, "add", f"{name}.txt")
        if name != "same":
            write(there / f"{name}.txt", "later")
    write(here / "here.txt", "staged as here")
    write(here / "x.txt", "staged as staged_here")
    git(here, "add", "x.txt")
    write(here / "x.txt", "later")
    commit(here, "c", committed="staged as committed")
    commit(here, "c", committed="later")
    write(here / "old.txt", "staged as old")
    git(here, "add", "old.txt")
    git(here, "reset", "-q")
    write(here / "old.txt", "not in any commit, nor in the index")
    write(there / "way" / "x.txt", "staged behind a symlink")
    git(there, "add", "way")
    write(there / "way" / "x.txt", "later")
    write(here.parent / "outside" / "x.txt", "staged behind a symlink")
    (here / "way").symlink_to(here.parent / "outside")

    outcome = compare()

    assert outcome.section("Staged content") == [
        "main/lost.txt", "main/old.txt", "main/way/x.txt"
    ]  # fmt: skip
    assert "main/same.txt" in names(outcome.section(UNSAVED))


def test_replaced_commit_here_still_has_its_content(
    there: Path, here: Path, compare: Compare
) -> None:
    write(there / "x.txt", "staged")
    git(there, "add", "x.txt")
    write(there / "x.txt", "later")
    commit(here, "has it", x="staged")
    commit(here, "has it no more", x="another")
    git(here, "replace", "HEAD~1", "HEAD~2")

    assert compare().section("Staged content") == []


# Files.


def set_time(path: Path, seconds: int) -> None:
    os.utime(path, (seconds, seconds), follow_symlinks=False)


def test_unsaved_and_private_files(there: Path, here: Path, compare: Compare) -> None:
    for repo in (there, here):
        write(repo / "same.txt", "same")
        write(repo / ".env", "TOKEN=1")
        (repo / "link").symlink_to("a.txt")
    write(there / "a.txt", "edited there")
    write(there / "missing.txt", "missing")
    write(there / "newer-here.txt", "old")
    write(here / "newer-here.txt", "new")
    write(there / "newer-there.txt", "new")
    write(here / "newer-there.txt", "old")
    for repo, name, time in (
        (there, "a.txt", 2_100_000_000),
        (there, "missing.txt", 1_700_000_000),
        (there, "newer-here.txt", 1_700_000_000),
        (here, "newer-here.txt", 1_700_000_060),
        (there, "newer-there.txt", 1_700_000_060),
        (here, "newer-there.txt", 1_700_000_000),
    ):
        set_time(repo / name, time)
    write(there / "sub" / ".env", "TOKEN=2")
    write(here / "only-here.txt", "mine")
    write(here / "sub2" / ".env", "mine")

    outcome = compare()

    assert outcome.code == 0
    unsaved = [
        re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", "TIME", line)
        for line in outcome.section(UNSAVED)
    ]
    assert unsaved == [
        "main/a.txt: different, newer in the Archive (TIME, here committed before "
        "that)",
        "main/missing.txt: missing (7 B, TIME)",
        "main/newer-here.txt: different, newer here (TIME, here TIME)",
        "main/newer-there.txt: different, newer in the Archive (TIME, here TIME)",
    ]
    assert names(outcome.section(PRIVATE)) == ["main/sub/.env"]


def test_edit_that_is_committed_here(there: Path, here: Path, compare: Compare) -> None:
    for name in ("a.txt", "new.txt", "later.txt", "deleted.txt"):
        write(there / name, f"work on {name}")
        write(here / name, f"work on {name}")
    git(here, "add", "-A")
    git(here, "commit", "-q", "-m", "done")
    # The commit still has them.
    write(here / "later.txt", "went on")
    (here / "deleted.txt").unlink()

    assert NOTHING in compare().out


def test_a_later_commit_here_is_newer(
    there: Path, here: Path, compare: Compare
) -> None:
    write(there / "a.txt", "edited there")
    set_time(there / "a.txt", 1_700_000_000)
    commit(here, "later", a="committed later")
    # The time of the file says when git wrote it.
    set_time(here / "a.txt", 1_600_000_000)

    (line,) = compare().section(UNSAVED)

    assert line.startswith("main/a.txt: different, newer here (")


def test_time_of_a_replaced_commit_here(
    there: Path, here: Path, compare: Compare, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Later than all commits but the one that is replaced.
    write(there / "a.txt", "edited there")
    set_time(there / "a.txt", 2_100_000_000)
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2100001000 +0000")
    commit(here, "later", a="committed later")
    git(here, "replace", "HEAD", "HEAD~1")

    (line,) = compare().section(UNSAVED)

    assert line.startswith("main/a.txt: different, newer here (")


def test_modes_and_symlinks(there: Path, here: Path, compare: Compare) -> None:
    (there / "run.sh").chmod(0o755)
    write(there / ".env", "TOKEN=1").chmod(0o600)
    write(here / ".env", "TOKEN=1").chmod(0o644)
    write(here / "sub.env" / "x", "x").chmod(0o755)
    write(there / "sub.env" / "x", "x")
    for name, target_there, target_here in (
        ("same", there / "a.txt", here / "a.txt"),
        ("outside", "/etc/hosts", "/etc/passwd"),
        ("relative", "a.txt", "b.txt"),
    ):
        (there / name).symlink_to(target_there)
        (here / name).symlink_to(target_here)
    write(there / "file", "a.txt")
    (here / "file").symlink_to("a.txt")
    write(there / "way" / "x.txt", "x")
    write(here / "real" / "x.txt", "x")
    (here / "way").symlink_to("real")
    write(there / "taken", "x")
    (here / "taken").mkdir()

    outcome = compare()

    lines = outcome.section(UNSAVED)
    assert names(lines) == [
        "main/file", "main/outside", "main/relative", "main/run.sh", "main/sub.env/x",
        "main/taken", "main/way/x.txt",
    ]  # fmt: skip
    assert "main/run.sh: same content, but executable only in the Archive" in lines
    assert "main/sub.env/x: same content, but executable only here" in lines
    assert any(line.startswith("main/way/x.txt: missing") for line in lines)
    assert outcome.section(PRIVATE) == []


def test_modes_that_git_does_not_trust(
    there: Path, here: Path, compare: Compare
) -> None:
    write(there / ".env", "TOKEN=1").chmod(0o777)
    write(here / ".env", "TOKEN=1")
    assert names(compare().section(PRIVATE)) == ["main/.env"]

    git(there, "config", "core.fileMode", "false")
    assert NOTHING in compare().out
    git(there, "config", "core.fileMode", "true")
    git(here, "config", "core.fileMode", "false")
    assert NOTHING in compare().out


def test_worktrees_are_matched_by_name(
    there: Path, here: Path, compare: Compare
) -> None:
    for repo, place in ((there, "x/feature"), (here, "y/feature")):
        git(repo, "worktree", "add", "-q", "-b", "f", str(repo.parent / place))
        write(repo.parent / place / "same.txt", "same")
    write(there.parent / "x/feature/new.txt", "new")
    gone = there.parent / "gone"
    git(there, "worktree", "add", "-q", str(gone))
    write(gone / "note.txt", "note")
    write(gone / ".env", "TOKEN=3")
    # A worktree without files of its own isn't worth a line.
    git(there, "worktree", "add", "-q", str(there.parent / "clean"))

    outcome = compare()

    assert outcome.section("Checkouts that aren't here") == ["worktrees/gone"]
    assert names(outcome.section(UNSAVED)) == [
        "worktrees/feature/new.txt", "worktrees/gone/note.txt"
    ]  # fmt: skip
    assert names(outcome.section(PRIVATE)) == ["worktrees/gone/.env"]
    # Any Checkout stands for the Project.
    from_worktree = compare(project=here.parent / "y" / "feature")
    assert f"Compared with: {here}\n" in from_worktree.out
    assert from_worktree.section(UNSAVED) == outcome.section(UNSAVED)


def test_larger_layers_are_only_counted(
    there: Path, here: Path, compare: Compare
) -> None:
    for number in range(5):
        write(there / "data" / f"{number}.bin", b"\0" * 20_000)
        write(there / f"top{number}.bin", b"\0" * 20_000)
    write(here / "top0.bin", b"\0" * 20_000)

    outcome = compare()

    assert NOTHING in outcome.out
    assert outcome.section("Also missing or different") == [
        "everything-else: 9 files, 175.8 KB, in main/data/, main/top1.bin, "
        "main/top2.bin and 2 more"
    ]


def test_many_files_are_grouped(there: Path, here: Path, compare: Compare) -> None:
    for number in range(1_500):
        write(there / "gen" / str(number % 3) / f"{number}.txt", "x")
    write(here / "gen" / "0" / "0.txt", "y")
    for number in range(10):
        write(there / "src" / f"{number}.txt", "x")
    set_time(there / "gen" / "1" / "7.txt", 2_100_000_000)

    outcome = compare()

    lines = outcome.section(UNSAVED)
    assert len(outcome.out.splitlines()) < 60
    assert names(lines) == [
        "main/gen/0/", "main/gen/1/", "main/gen/2/",
        *(f"main/src/{number}.txt" for number in range(10)),
    ]  # fmt: skip
    assert lines[0].startswith("main/gen/0/: 500 files, 500 B: 499 missing, 1 differ")
    assert "main/gen/1/: 500 files, 500 B: 500 missing" in lines
    newest = lines[lines.index("main/gen/1/: 500 files, 500 B: 500 missing") + 1]
    assert newest.startswith("  newest: 7.txt, ")


def test_plain_directories(
    home: Path, there: Path, here: Path, backups: Backups, compare: Compare
) -> None:
    old = write(home / "there" / "notes" / "a.txt", "a").parent
    new = write(here.parent / "papers" / "a.txt", "a").parent
    archive = backups.run(old).archive
    assert NOTHING in compare.archive(archive, new).out

    write(new / "a.txt", "changed")
    outcome = compare.archive(archive, new)
    assert names(outcome.section(PRIVATE)) == ["main/a.txt"]
    assert "commit" not in outcome.out
    assert "so it has no commits" in compare.archive(archive, here).out


@pytest.mark.parametrize("nested", [False, True])
def test_stash_list_here_that_is_damaged(
    nested: bool, upstream: Path, there: Path, here: Path, backups: Backups
) -> None:
    project, repo = here, here
    if nested:
        repo = clone(upstream, here / "lib")
    for text in ("one", "two"):
        write(repo / "a.txt", text)
        git(repo, "stash", "push", "-q", "-m", text)
    archive = backups.run(project).archive
    key = ("--key", str(backups.key_file))
    same = backups.outcome("compare", str(archive), str(project), *key)
    assert (same.code, NOTHING in same.out) == (0, True), same.out
    log = repo / ".git" / "logs" / "refs" / "stash"
    write(log, b"garbage\n" + log.read_bytes().split(b"\n", 1)[1])
    before = tree_state(project)

    outcome = backups.outcome("compare", str(archive), str(project), *key)

    assert tree_state(project) == before
    assert outcome.code == 1
    where = f"{repo}: " if nested else ""
    text = f"{where}Older stashes here can count as missing, because git's list of them"
    assert text in outcome.out
    assert "stash@{1}: " in outcome.out


def test_unreadable_files_here(there: Path, here: Path, compare: Compare) -> None:
    write(there / "a.txt", "b")
    write(here / "a.txt", "c")
    real = os.open

    def refuse(path, *args, **kwargs):
        if str(path) == str(here / "a.txt"):
            raise PermissionError(13, "Permission denied")
        return real(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("private_sync.compare_files.os.open", refuse)
        outcome = compare()

    assert outcome.code == 1
    title = "Files here that can't be read"
    assert outcome.section(title) == [f"{here / 'a.txt'}: Permission denied"]
