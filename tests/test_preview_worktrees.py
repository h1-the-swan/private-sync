import os
import shutil
from pathlib import Path

import pytest
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
EMPTY = ("0", "0 B")


def add_worktree(repo: Path, path: Path, *options: str) -> Path:
    git(repo, "worktree", "add", "-q", *options, str(path))
    return path


# Every Checkout belongs to the same Project.


def test_any_checkout_gives_the_same_preview(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.log\n", "a.txt": 10})
    first = add_worktree(repo, tmp_path / "first")
    second = add_worktree(repo, tmp_path / "second", "--detach")
    write(repo / "new.txt", 1)
    write(first / "new.txt", 20)
    write(second / "a.txt", 300)
    write(second / "secret.log", 4000)
    for checkout in (repo, first, second):
        write(checkout / "large.log", b"\0" * 16 * KB)

    result = preview(repo)

    assert result.code == 0
    assert f"Project: {repo} (git repository)" in result.out
    assert "Checkouts: main checkout and 2 linked worktrees" in result.out
    assert result.layer("unsaved") == ("3", "321 B")
    assert result.layer("small-private") == ("1", "3.9 KB")
    assert result.layer("everything-else") == ("1", "16.0 KB")
    assert result.layer("extras") == ("2", "32.0 KB")
    assert preview(first).out == result.out
    assert preview(second).out == result.out
    assert preview(repo / ".git").out == result.out


def test_no_worktrees_leaves_out_their_files(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = add_worktree(repo, repo / "linked")
    gone = add_worktree(repo, tmp_path / "gone")
    shutil.rmtree(gone)
    write(repo / "new.txt", 1)
    write(linked / "new.txt", 20)

    result = preview(linked, "--no-worktrees")

    assert result.code == 0
    assert "Checkouts: main checkout (1 linked worktree left out)" in result.out
    assert result.layer("unsaved") == ("1", "1 B")


def test_directory_inside_a_checkout_is_a_plain_directory(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"src/a.txt": 10})
    linked = add_worktree(repo, tmp_path / "linked")

    result = preview(linked / "src")

    assert result.code == 0
    assert f"Project: {linked / 'src'} (plain directory)" in result.out
    assert "Checkouts" not in result.out
    assert "Commits" not in result.out
    assert result.layer("small-private") == ("1", "10 B")


# Checkouts inside other Checkouts.


@pytest.mark.parametrize("parent", [".", "trees", "build", "node_modules/deep"])
@pytest.mark.parametrize("gitignored", [True, False])
def test_nested_worktree_is_counted_once_as_a_worktree(
    parent: str, gitignored: bool, tmp_path: Path, preview
) -> None:
    ignore = "trees/\nbuild/\nnode_modules/\ninner/\n" if gitignored else "none\n"
    repo = make_repo(tmp_path / "repo", {".gitignore": ignore, "a.txt": 10})
    inner = add_worktree(repo, repo / parent / "inner")
    innermost = add_worktree(repo, inner / "innermost")
    write(inner / "new.txt", 20)
    write(inner / "large.bin", b"\0" * 16 * KB)
    write(innermost / "new.txt", 300)

    result = preview(repo)

    assert result.code == 0
    assert "main checkout and 2 linked worktrees" in result.out
    assert result.layer("unsaved") == ("3", "16.3 KB")
    assert result.layer("small-private") == EMPTY
    assert "history also covers 6 tracked" in result.out
    assert preview(innermost).out == result.out


def test_main_checkout_inside_a_linked_worktree(tmp_path: Path, preview) -> None:
    elsewhere = make_repo(tmp_path / "repo", {"a.txt": 10})
    outer = add_worktree(elsewhere, tmp_path / "outer")
    repo = elsewhere.rename(outer / "repo")
    git(repo, "worktree", "repair", str(outer))
    write(outer / "beside" / "new.txt", 20)
    write(repo / "new.txt", 1)

    result = preview(outer)

    assert result.code == 0
    assert f"Project: {repo} (git repository)" in result.out
    assert result.layer("unsaved") == ("2", "21 B")
    assert preview(repo).out == result.out


# Checkouts that are missing or damaged.


def test_missing_worktree_is_a_problem_named_as_git_names_it(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    add_worktree(repo, tmp_path / "one" / "same")
    # git calls the second one same1, after the directory's name was taken.
    gone = add_worktree(repo, tmp_path / "two" / "same", "-b", "other")
    write(gone / "a.txt", 20)
    git(gone, "commit", "-q", "-am", "only in the missing worktree")
    git(gone, "checkout", "-q", "--detach")
    git(repo, "branch", "-q", "-D", "other")
    shutil.rmtree(gone)
    write(repo / "new.txt", 1)

    result = preview(repo)

    assert result.code == 1
    assert "main checkout and 1 linked worktree\n" in result.out
    problems = result.section("Problems")
    assert f"missing worktree same1 at {gone}: its files can't be saved" in problems
    assert "Commits on no remote: 2" in result.out
    assert result.layer("unsaved") == ("1", "1 B")


def test_locked_worktree_on_an_unused_mount_point(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    drive = add_worktree(repo, tmp_path / "drive")
    git(repo, "worktree", "lock", "--reason", "on a portable drive", str(drive))
    shutil.rmtree(drive)
    drive.mkdir()

    result = preview(repo)

    assert result.code == 1
    assert "is empty (locked: on a portable drive)" in result.section("Problems")


@pytest.mark.parametrize("dot_git", ["junk\n", "gitdir: /nowhere/at/all\n", None])
def test_worktree_with_a_damaged_git_file_keeps_its_files(
    dot_git: str | None, tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = add_worktree(repo, repo / "linked")
    if dot_git is None:
        (linked / ".git").unlink()
    else:
        write(linked / ".git", dot_git)
    write(linked / "new.txt", 20)
    write(linked / "large.bin", b"\0" * 16 * KB)
    write(repo / "new.txt", 1)

    result = preview(repo)

    assert result.code == 1
    assert "worktree linked: all files are split by size" in result.section("Problems")
    assert result.section("Problems").count("\n") == 1
    assert result.layer("unsaved") == ("1", "1 B")
    assert result.layer("small-private") == ("2", "30 B")
    assert result.layer("extras") == ("1", "16.0 KB")


def test_worktree_replaced_by_another_repository_is_missing(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = add_worktree(repo, tmp_path / "linked")
    shutil.rmtree(linked)
    make_repo(linked, {})
    write(linked / "theirs.txt", 20)

    result = preview(repo)

    assert result.code == 1
    assert "belongs to another repository" in result.section("Problems")
    assert result.layer("unsaved") == EMPTY


def test_damaged_record_of_a_worktree_is_reported(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    add_worktree(repo, tmp_path / "linked")
    (repo / ".git" / "worktrees" / "linked" / "gitdir").unlink()

    result = preview(repo)

    assert result.code == 1
    assert (
        "missing worktree linked: its files can't be saved, because git's record"
        in result.section("Problems")
    )


def test_moved_main_checkout(tmp_path: Path, preview) -> None:
    make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = add_worktree(tmp_path / "repo", tmp_path / "linked")
    moved = (tmp_path / "repo").rename(tmp_path / "moved")

    from_main = preview(moved)

    assert from_main.code == 1
    assert "main checkout and 1 linked worktree" in from_main.out
    assert "worktree linked: all files are split by size" in from_main.section(
        "Problems"
    )
    assert from_main.layer("small-private") == ("1", "10 B")

    # From here, nothing leads to the main checkout.
    from_linked = preview(linked)

    assert from_linked.code == 1
    assert f"Project: {linked} (git repository)" in from_linked.out
    assert "git failed" in from_linked.section("Problems")
    assert from_linked.layer("small-private") == ("1", "10 B")


def test_moved_worktree_is_found_when_starting_from_it(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = add_worktree(repo, tmp_path / "linked")
    write(linked / "new.txt", 20)
    moved = linked.rename(tmp_path / "moved")

    result = preview(moved)

    assert result.code == 0
    assert "git worktree repair" in result.section("Notes")
    assert result.layer("unsaved") == ("1", "20 B")
    assert "missing worktree linked" in preview(repo).section("Problems")


def test_copied_worktree_is_a_problem(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = add_worktree(repo, tmp_path / "linked")
    copy = shutil.copytree(linked, tmp_path / "copy")
    write(copy / "new.txt", 20)

    result = preview(copy)

    assert result.code == 1
    assert f"{copy}: its files aren't counted" in result.section("Problems")
    assert f"Project: {repo} " in result.out


# Unusual places for the git directory.


@pytest.mark.parametrize("location", ["project.git", "project/.bare", "project/.git"])
def test_bare_repository_has_only_linked_worktrees(
    location: str, tmp_path: Path, preview
) -> None:
    source = make_repo(tmp_path / "source", {".gitignore": "*.bin\n", "a.txt": 10})
    bare = tmp_path / location
    git(tmp_path, "clone", "-q", "--bare", str(source), str(bare))
    if bare.name == ".bare":
        write(bare.parent / ".git", "gitdir: ./.bare\n")
    first = add_worktree(bare, tmp_path / "project" / "first")
    add_worktree(bare, tmp_path / "project" / "deep" / "second")
    write(first / "new.txt", 20)
    write(first / "large.bin", b"\0" * 16 * KB)

    result = preview(first)

    assert result.code == 0
    root = bare if bare.name == "project.git" else bare.parent
    assert f"Project: {root} (bare git repository)" in result.out
    assert "Checkouts: 2 linked worktrees" in result.out
    assert result.layer("unsaved") == ("1", "20 B")
    assert result.layer("everything-else") == EMPTY
    assert result.layer("extras") == ("1", "16.0 KB")
    assert "Notes" not in result.out
    starts = [bare] if bare.name == "project.git" else [bare, bare.parent]
    for start in starts:
        assert preview(start).out == result.out

    without = preview(bare, "--no-worktrees")
    assert "Checkouts: none (2 linked worktrees left out)" in without.out
    assert without.layer("unsaved") == EMPTY


def test_files_beside_a_bare_repository_are_mentioned(tmp_path: Path, preview) -> None:
    project = tmp_path / "project"
    git(tmp_path, "init", "-q", "--bare", str(project / ".bare"))
    write(project / ".git", "gitdir: ./.bare\n")
    git(project, "worktree", "add", "-q", "--orphan", "trees/main")
    write(project / ".env", 10)
    # Its text is recorded, although it is in no Checkout.
    write(project / ".private-sync-rules", "never *.tmp\n")
    write(project / "notes" / "a.md", 10)
    write(project / "trees" / "todo.txt", 10)

    result = preview(project)

    assert ": .env, notes/, trees/todo.txt\n" in result.section("Notes")


def test_files_in_the_directory_of_a_bare_repository_are_mentioned(
    tmp_path: Path, preview
) -> None:
    source = make_repo(tmp_path / "source", {"a.txt": 10})
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--bare", str(source), str(project))
    add_worktree(project, project / "trees" / "topic")
    write(project / ".private-sync-rules", "never *.tmp\n")

    # Whatever git and its extensions keep there is no reason for a note.
    git(project, "fetch", "-q", "origin", "main")
    git(project, "gc", "-q")
    for name in ("ORIG_HEAD", "COMMIT_EDITMSG", "gc.log", "HEAD.lock", "lfs/tmp/x"):
        write(project / name, "")
    assert "Notes" not in preview(project).out

    write(project / ".env", 10)
    write(project / "README", 10)
    write(project / "shared" / "a.md", 10)
    write(project / "trees" / "todo.txt", 10)

    result = preview(project)

    assert result.code == 0
    expected = f"in {project} but in no Checkout, so not counted: "
    assert expected + ".env, README, shared/, trees/todo.txt" in result.section("Notes")


@pytest.mark.parametrize(
    ("location", "pointer"),
    [("project/.bare", None), ("project/project.git", "gitdir: project.git\n")],
)
def test_other_bare_repositories_are_identified_by_their_own_directory(
    location: str, pointer: str | None, tmp_path: Path, preview
) -> None:
    bare = tmp_path / location
    git(tmp_path, "init", "-q", "--bare", str(bare))
    if pointer is not None:
        write(bare.parent / ".git", pointer)

    assert f"Project: {bare} (bare git repository)" in preview(bare).out


def test_worktrees_inside_a_shallow_bare_repository(tmp_path: Path, preview) -> None:
    source = make_repo(tmp_path / "source", {"a.txt": 10})
    bare = tmp_path / "project.git"
    git(tmp_path, "clone", "-q", "--bare", "--depth=1", source.as_uri(), str(bare))
    linked = add_worktree(bare, bare / "linked")
    write(linked / "large.bin", b"\0" * 1000 * KB)

    result = preview(linked)

    assert result.code == 0
    assert result.layer("unsaved") == ("1", "1000.0 KB")
    assert float(result.layer("history")[1].strip("~ KB")) < 200


def test_core_bare_set_by_mistake_still_counts_the_files(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = add_worktree(repo, tmp_path / "linked")
    git(repo, "config", "core.bare", "true")
    write(repo / "new.txt", 20)

    result = preview(linked)

    assert result.code == 1
    assert "git failed" in result.section("Problems")
    assert result.layer("small-private") == ("2", "30 B")


def test_main_checkout_with_its_git_directory_elsewhere(
    tmp_path: Path, preview
) -> None:
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", "--separate-git-dir", "store", str(repo))
    write(repo / "a.txt", 10)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    linked = add_worktree(repo, tmp_path / "linked")

    from_main = preview(repo)
    from_linked = preview(linked)

    assert from_main.code == 0
    assert f"Project: {repo} (git repository)" in from_main.out
    assert "main checkout and 1 linked worktree" in from_main.out
    assert from_linked.code == 1
    assert "missing main checkout" in from_linked.section("Problems")


def test_submodule_with_a_linked_worktree_is_its_own_project(
    tmp_path: Path, preview
) -> None:
    library = make_repo(tmp_path / "library", {"lib.py": 10})
    repo = make_repo(tmp_path / "repo", {"a.txt": 1})
    git(
        repo,
        *("-c", "protocol.file.allow=always"),
        *("submodule", "add", "-q", str(library), "sub"),
    )
    linked = add_worktree(repo / "sub", tmp_path / "linked")

    result = preview(linked)

    assert result.code == 0
    assert f"Project: {repo / 'sub'} (git repository)" in result.out
    assert preview(repo / "sub").out == result.out


# History over all Checkouts.


def test_commits_on_no_remote(tmp_path: Path, preview) -> None:
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    git(repo, "remote", "add", "origin", str(remote))

    def commit(checkout: Path, name: str) -> None:
        write(checkout / name, name)
        git(checkout, "add", name)
        git(checkout, "commit", "-q", "-m", name)

    assert "Commits on no remote: 1\n" in preview(repo).out
    git(repo, "push", "-q", "origin", "main")
    # A branch with no upstream, whose commits are all on the remote.
    git(repo, "branch", "--no-track", "copy")
    assert "Commits on no remote: 0\n" in preview(repo).out

    git(repo, "switch", "-q", "-c", "side")
    commit(repo, "side-1")
    commit(repo, "side-2")
    git(repo, "switch", "-q", "main")
    assert "Commits on no remote: 2\n" in preview(repo).out

    linked = add_worktree(repo, tmp_path / "linked", "--detach")
    commit(linked, "detached")
    assert "Commits on no remote: 3\n" in preview(repo).out

    git(repo, "checkout", "-q", "--detach")
    commit(repo, "tagged")
    git(repo, "tag", "kept")
    git(repo, "switch", "-q", "main")
    assert "Commits on no remote: 4\n" in preview(repo).out

    write(repo / "a.txt", 20)
    git(repo, "stash", "-q")
    assert "Commits on no remote: 4\n" in preview(linked).out


def test_history_covers_every_checkout(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 1})
    linked = add_worktree(repo, tmp_path / "linked", "--detach")
    write(linked / "detached.bin", os.urandom(40 * KB))
    git(linked, "add", "-A")
    git(linked, "commit", "-q", "-m", "detached")
    write(linked / "staged.bin", os.urandom(30 * KB))
    git(linked, "add", "-A")
    (linked / "staged.bin").unlink()

    result = preview(repo)

    assert 70 <= float(result.layer("history")[1].strip("~ KB")) < 75
    assert preview(repo, "--no-worktrees").layer("history") == result.layer("history")


# Output with many Checkouts.


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_paths_in_many_checkouts_take_one_line(tmp_path: Path, preview) -> None:
    ignore = ".gitignore\nnode_modules/\nvendor/\nrun/\n"
    repo = make_repo(tmp_path / "repo", {".gitignore": ignore})
    checkouts = [repo]
    checkouts += [add_worktree(repo, tmp_path / f"linked-{n}") for n in range(5)]
    for checkout in checkouts:
        write(checkout / "node_modules" / "a.js", 10)
        (checkout / "vendor").mkdir()
        (checkout / "vendor" / "lib").mkdir(mode=0)
        (checkout / "run").mkdir()
        os.mkfifo(checkout / "run" / "queue")
    os.mkfifo(checkouts[3] / "odd")

    result = preview(repo)

    assert "node_modules (6)" in result.out
    assert result.section("Ignored") == "  node_modules/ (in 6 Checkouts)\n"
    assert "vendor/lib/ (in 6 Checkouts): can't" in result.section("Problems")
    assert result.section("Problems").count("\n") == 1
    notes = result.section("Notes")
    assert notes.splitlines() == [
        "  a socket, pipe or device, which isn't saved",
        "    - run/queue (in 6 Checkouts)",
        "    - worktree linked-2, odd",
    ]


# The source is left alone.


def test_no_checkout_is_changed(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = add_worktree(repo, tmp_path / "linked")
    shutil.rmtree(add_worktree(repo, tmp_path / "gone"))
    write(linked / "new.txt", 10)
    write(repo / "a.txt", 11)
    git(repo, "stash", "-q")
    for path in [repo / "a.txt", linked / "a.txt", *repo.glob(".git/worktrees/*/*")]:
        os.utime(path, (1, 1))
    before = tree_state(tmp_path)

    preview(linked)

    assert tree_state(tmp_path) == before
