"""What `preview` says about work that exists only on this machine."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from json_helpers import run_json
from project_helpers import git, make_repo, tree_state, write
from recording_remote import Remote

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

BRANCHES = "Branches with commits on no remote"


@pytest.fixture
def only_here(capsys: pytest.CaptureFixture[str]):
    """The field of the JSON output."""

    def run(repo: Path, *options: str) -> dict | None:
        result = run_json(capsys, "preview", str(repo), "--json", *options)
        return result.preview["only_here"]

    return run


def commit(checkout: Path, name: str, date: str = "2026-01-01") -> str:
    write(checkout / name, name)
    git(checkout, "add", name)
    env = os.environ | {"GIT_COMMITTER_DATE": f"{date}T12:00:00Z"}
    subprocess.run(
        ["git", "-C", str(checkout), "commit", "-q", "-m", name], check=True, env=env
    )
    return git(checkout, "rev-parse", "HEAD").strip()


def add_remote(repo: Path, name: str) -> None:
    place = repo.parent / f"{name}.git"
    git(repo, "init", "-q", "--bare", str(place))
    git(repo, "remote", "add", name, str(place))


def names(found: dict) -> list[str]:
    return [branch["name"] for branch in found["branches"]["items"]]


def test_says_that_there_is_no_remote(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})

    result = preview(repo)

    assert result.code == 0
    assert "Commits on no remote: 1 (the repository has no remote)\n" in result.out
    add_remote(repo, "origin")
    assert "Commits on no remote: 1\n" in preview(repo).out


def test_says_that_there_are_no_commits(tmp_path: Path, preview, only_here) -> None:
    repo = make_repo(tmp_path / "repo", {})
    write(repo / "a.txt", 10)
    line = "Commits on no remote: 0 (the repository has no commits{})\n"

    result = preview(repo)

    assert result.code == 0
    assert line.format(" and no remote") in result.out
    assert BRANCHES not in result.out
    assert only_here(repo) == {
        "has_commits": False,
        "branches": {"items": [], "omitted": {"count": 0, "size": None}},
        "commits_on_no_branch": 0,
        "stashes": 0,
        "commits_only_in_reflogs": 0,
    }
    add_remote(repo, "origin")
    assert line.format("") in preview(repo).out
    # The checked out branch has no commits, but another one does.
    commit(repo, "b.txt")
    git(repo, "switch", "-q", "--orphan", "new")
    assert "Commits on no remote: 1\n" in preview(repo).out
    assert only_here(repo)["has_commits"]


def test_branches_with_unpushed_commits(tmp_path: Path, preview, only_here) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    for name in ("origin", "backup"):
        add_remote(repo, name)
    git(repo, "push", "-q", "origin", "main")
    for name, date in (("old", "2024-03-04"), ("new", "2025-06-07")):
        git(repo, "switch", "-q", "-c", name, "main")
        commit(repo, f"{name}.txt", date)
        commit(repo, f"{name}-2.txt", date)
    git(repo, "branch", "also-old", "old")
    # These have all their commits on some remote, whatever their upstream is.
    git(repo, "branch", "--no-track", "copy", "main")
    git(repo, "switch", "-q", "-c", "elsewhere", "main")
    commit(repo, "elsewhere.txt")
    git(repo, "push", "-q", "backup", "elsewhere")

    result = preview(repo)

    assert result.code == 0
    assert "Commits on no remote: 4\n" in result.out
    assert result.section(BRANCHES).splitlines() == [
        "  new: 2025-06-07",
        "  also-old: 2024-03-04",
        "  old: 2024-03-04",
    ]
    assert only_here(repo)["branches"]["items"] == [
        {"name": "new", "latest_commit_time": "2025-06-07T12:00:00Z"},
        {"name": "also-old", "latest_commit_time": "2024-03-04T12:00:00Z"},
        {"name": "old", "latest_commit_time": "2024-03-04T12:00:00Z"},
    ]
    cut = only_here(repo, "--top", "1")["branches"]
    assert [branch["name"] for branch in cut["items"]] == ["new"]
    assert cut["omitted"] == {"count": 2, "size": None}
    section = preview(repo, "--top", "1").section(BRANCHES)
    assert section == "  new: 2025-06-07\n  and 2 more\n"
    git(repo, "push", "-q", "origin", "--all")
    assert BRANCHES not in preview(repo).out


def test_commits_on_no_branch(tmp_path: Path, preview, only_here) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "--detach", str(linked))
    commit(linked, "detached.txt")
    git(repo, "checkout", "-q", "--detach")
    commit(repo, "tagged.txt")
    git(repo, "tag", "kept")
    git(repo, "switch", "-q", "main")

    result = preview(repo)

    assert "Commits on no remote: 3 (" in result.out
    branch, others = result.section(BRANCHES).splitlines()
    assert branch.startswith("  main: ")
    assert others == "  on no branch, but on a tag or a detached HEAD: 2 commits"
    assert only_here(repo)["commits_on_no_branch"] == 2
    assert only_here(repo)["commits_only_in_reflogs"] == 0


def test_branch_names_are_printed_safely(tmp_path: Path, preview, only_here) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    git(repo, "branch", "-m", 'say"hi')
    # A letter that reverses the text after it, and a byte that isn't UTF-8.
    git(repo, "branch", "a\u202eb")
    git(repo, "branch", os.fsdecode(b"b\xff"))

    section = preview(repo).section(BRANCHES)

    shown = {line.rpartition(": ")[0].strip() for line in section.splitlines()}
    assert shown == {r'"say\"hi"', r'"a\342\200\256b"', r'"b\377"'}
    assert set(names(only_here(repo))) == {'say"hi', "a\u202eb", r'"b\377"'}


def test_stashes_are_counted(tmp_path: Path, preview, only_here) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    assert "Stashes" not in preview(repo).out
    for checkout, size in ((repo, 20), (linked, 30)):
        write(checkout / "a.txt", size)
        git(checkout, "stash", "-q")

    result = preview(repo)

    assert result.code == 0
    assert "Stashes: 2\n" in result.out
    assert "Commits on no remote: 1 (" in result.out
    assert "reflog" not in result.out
    assert only_here(repo)["stashes"] == 2
    # git still has the newest one without its reflog.
    (repo / ".git/logs/refs/stash").unlink()
    assert only_here(repo)["stashes"] == 1


def test_commits_that_only_a_reflog_has(tmp_path: Path, preview, only_here) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "--detach", str(linked))
    # One whose branch is gone, and two that only the HEAD of a worktree was at.
    git(repo, "switch", "-q", "-c", "gone")
    commit(repo, "gone.txt")
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "gone")
    commit(linked, "one.txt")
    commit(linked, "two.txt")
    git(linked, "checkout", "-q", "main~0")
    before = tree_state(repo)

    result = preview(repo)

    assert result.code == 0
    line = "Commits that only a reflog has, which aren't saved: 3\n"
    assert line in result.out
    assert line in preview(repo, "--no-worktrees").out
    assert "Commits on no remote: 1 (" in result.out
    assert only_here(repo)["commits_only_in_reflogs"] == 3
    assert tree_state(repo) == before


def test_commits_that_a_backup_saves_for_another_reason(
    tmp_path: Path, only_here
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
    # ORIG_HEAD names the commit, and is saved unless the Checkout is left out.
    commit(linked, "reset.txt")
    git(linked, "reset", "-q", "--hard", "HEAD~1")
    assert only_here(repo)["commits_only_in_reflogs"] == 0
    assert only_here(repo, "--no-worktrees")["commits_only_in_reflogs"] == 1
    # A ref that only the worktree has.
    git(linked, "update-ref", "refs/worktree/kept", "side@{1}")
    (repo / ".git/worktrees/linked/ORIG_HEAD").unlink()
    assert only_here(repo)["commits_only_in_reflogs"] == 0
    git(linked, "update-ref", "-d", "refs/worktree/kept")
    assert only_here(repo)["commits_only_in_reflogs"] == 1


def test_replacement_refs_hide_nothing(tmp_path: Path, preview, only_here) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    add_remote(repo, "origin")
    git(repo, "push", "-q", "origin", "main")
    first = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "switch", "-q", "--orphan", "side")
    commit(repo, "side.txt")
    # With it, the commit on the remote seems to build on that of the branch.
    git(repo, "replace", "--graft", first, "side")

    assert "Commits on no remote: 1\n" in preview(repo).out
    assert names(only_here(repo)) == ["side"]


@pytest.mark.parametrize(
    "options",
    [["--depth=2"], ["--filter=blob:none"], ["--depth=2", "--filter=tree:0"]],
    ids=["shallow", "no blobs", "shallow, no trees"],
)
def test_incomplete_clone(
    options: list[str], tmp_path: Path, preview, only_here
) -> None:
    remote = Remote(tmp_path)
    repo = remote.clone(tmp_path / "repo", *options)
    git(repo, "switch", "-q", "-c", "side")
    commit(repo, "lost.txt")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    # It names a commit that isn't here.
    write(repo / ".git/ORIG_HEAD", "1" * 40 + "\n")
    commit(repo, "own.txt", "2025-06-07")
    write(repo / "own.txt", "changed")
    git(repo, "stash", "-q")
    before = tree_state(repo)
    remote.trace.unlink(missing_ok=True)

    result = preview(repo)

    assert result.code == 0
    assert "Commits on no remote: 1\n" in result.out
    assert result.section(BRANCHES) == "  side: 2025-06-07\n"
    # An Archive has all of git's object files.
    line = "Commits that only a reflog has, saved only among git's object files: 1\n"
    assert line in result.out
    assert "aren't saved" not in result.out
    found = only_here(repo)
    assert (found["stashes"], found["commits_only_in_reflogs"]) == (1, 1)
    assert not remote.was_contacted
    assert tree_state(repo) == before


def test_what_git_cannot_tell_is_unknown(tmp_path: Path, preview, only_here) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    git(repo, "switch", "-q", "-c", "gone")
    parent = commit(repo, "parent.txt")
    commit(repo, "child.txt")
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "gone")
    lost = repo / ".git/objects" / parent[:2] / parent[2:]
    lost.unlink()

    result = preview(repo)

    # Nothing that a backup saves is damaged.
    assert result.code == 0
    assert "Commits that only a reflog has, which aren't saved: unknown" in result.out
    assert only_here(repo)["commits_only_in_reflogs"] is None
    write(repo / ".git/refs/heads/broken", "garbage\n")
    result = preview(repo)
    assert result.code == 1
    assert "Commits on no remote: unknown\n" in result.out
    assert "reflog has" not in result.out
    assert only_here(repo) is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
@pytest.mark.parametrize(
    "place, mode, stashes",
    [
        ("rebase-merge", 0, 1),
        ("rebase-apply", 0, 1),
        ("sequencer", 0, 1),
        ("ORIG_HEAD", 0, 1),
        ("worktrees/linked/refs/worktree", 0o400, 1),
        ("worktrees/linked/refs/worktree", 0, 1),
        ("logs/HEAD", 0, 1),
        ("logs/refs/heads", 0, 1),
        ("worktrees/linked/logs/HEAD", 0, 1),
        ("logs/refs/stash", 0, None),
    ],
)
def test_what_cannot_be_read_is_unknown(
    place: str, mode: int, stashes: int | None, tmp_path: Path, preview, only_here
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    git(linked, "update-ref", "refs/worktree/kept", "HEAD")
    write(repo / "a.txt", 20)
    git(repo, "stash", "-q")
    for name in ("rebase-merge", "rebase-apply", "sequencer"):
        (repo / ".git" / name).mkdir()
    write(repo / ".git/ORIG_HEAD", git(repo, "rev-parse", "HEAD"))
    assert only_here(repo)["commits_only_in_reflogs"] == 0
    path = repo / ".git" / place
    before = path.stat().st_mode
    path.chmod(mode)
    try:
        result = preview(repo)
        found = only_here(repo)
    finally:
        path.chmod(before)

    # Of these, only the reflog of the stashes has something that a backup saves.
    assert result.code == (1 if stashes is None else 0)
    assert ("Stashes: unknown\n" in result.out) == (stashes is None)
    assert "Commits that only a reflog has, which aren't saved: unknown" in result.out
    assert found["commits_only_in_reflogs"] is None
    assert found["stashes"] == stashes
    assert found["branches"]["items"]


@pytest.mark.parametrize("options", [[], ["--filter=blob:none"], ["--depth=2"]])
def test_commits_that_are_still_to_be_picked(
    options: list[str], tmp_path: Path, only_here
) -> None:
    remote = Remote(tmp_path)
    repo = remote.clone(tmp_path / "repo", *options)
    git(repo, "switch", "-q", "-c", "gone")
    for number in range(4):
        commit(repo, "same.txt")
        write(repo / "same.txt", f"{number}")
        git(repo, "commit", "-q", "-a", "-m", f"{number}")
    git(repo, "switch", "-q", "main")
    commit(repo, "same.txt")
    write(repo / "same.txt", "other")
    git(repo, "commit", "-q", "-a", "-m", "other")
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "cherry-pick", "main..gone")
    git(repo, "branch", "-q", "-D", "gone")
    remote.trace.unlink(missing_ok=True)

    # The list of what is still to be done has their ids, but shortened.
    assert only_here(repo)["commits_only_in_reflogs"] == 0
    assert not remote.was_contacted


def test_plain_and_bare_directories(tmp_path: Path, preview, only_here) -> None:
    write(tmp_path / "plain/a.txt", 10)
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    bare = tmp_path / "bare.git"
    git(repo, "clone", "-q", "--bare", str(repo), str(bare))

    assert only_here(tmp_path / "plain") is None
    # It has a remote, but no remote-tracking branches.
    assert "Commits on no remote: 1\n" in preview(bare).out
    assert names(only_here(bare)) == ["main"]


def test_short_preview_leaves_the_branches_out(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "all/repo", {"a.txt": 10})
    write(repo / "a.txt", 20)
    git(repo, "stash", "-q")

    result = preview(tmp_path / "all", "--multi-project")

    assert "Commits on no remote: 1 (the repository has no remote)\n" in result.out
    assert "Stashes: 1\n" in result.out
    assert BRANCHES not in result.out
