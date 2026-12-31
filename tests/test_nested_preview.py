"""What `preview` and `explain` say about repositories inside a Project."""

import os
import shutil
from pathlib import Path

import pytest
from nested_helpers import add_submodule, clone, commit
from project_helpers import git, make_repo, tree_state, write

KB = 1024


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """What stands for a remote."""
    files = {
        "code.py": "code\n" * 500,
        "README": "read me",
        ".gitignore": "*.env\nnode_modules/\n",
    }
    return make_repo(tmp_path / "library", files)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    ignore = "/ignored/\n/build/\nnode_modules/\n.venv/\n"
    return make_repo(tmp_path / "repo", {"a.txt": 1, ".gitignore": ignore})


def test_submodule_that_has_lost_its_git_file(
    repo: Path, library: Path, preview, explain
) -> None:
    nested = add_submodule(repo, library, "lib")
    (nested / ".git").unlink()
    write(nested / "large.env", b"\0" * 20 * KB)
    empty = add_submodule(repo, library, "empty")
    shutil.rmtree(empty)
    empty.mkdir()

    result = preview(repo)

    assert result.code == 1
    (problem,) = result.section("Problems").splitlines()
    assert "lib: " in problem and "has lost its `.git`" in problem
    # As for any file that git says nothing about, the size decides.
    assert explain(nested / "large.env").layer == "everything-else"
    assert explain(nested / "code.py").layer == "small-private"


def test_clone_in_an_untracked_directory(repo: Path, library: Path, preview) -> None:
    nested = clone(library, repo / "vendor" / "lib")
    write(nested / "code.py", "edited")
    write(nested / "new.py", 10)
    write(nested / "secret.env", 5)
    commit(nested, "local.txt", "mine")
    before = tree_state(repo)

    result = preview(repo)

    assert result.code == 0
    assert result.section("Problems") == ""
    assert result.layer("unsaved") == ("2", "16 B")
    assert result.layer("small-private") == ("1", "5 B")
    assert "Nested repositories: 1, with 1 commit on no remote" in result.out
    assert "vendor/lib: 1 commit on no remote" in result.section("Nested repo")
    assert tree_state(repo) == before


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
@pytest.mark.parametrize("place", [".git/logs/refs/stash", ".git/logs"])
def test_stashes_of_a_clone_that_cannot_be_read(
    place: str, repo: Path, library: Path, preview
) -> None:
    nested = clone(library, repo / "lib")
    for text in ("one", "two"):
        write(nested / "code.py", text)
        git(nested, "stash", "-q")
    git(nested, "pack-refs", "--all")
    before = (nested / place).stat().st_mode
    (nested / place).chmod(0)
    try:
        result = preview(repo)
    finally:
        (nested / place).chmod(before)

    assert result.code == 1
    (problem,) = result.section("Problems").splitlines()
    assert problem.startswith("  lib: older stashes may be missing")


@pytest.mark.parametrize(
    "place", ["ignored/lib", "node_modules/x", "build", ".venv/src/x"]
)
def test_clone_in_an_ignored_directory(
    place: str, repo: Path, library: Path, preview
) -> None:
    if place.startswith(".venv"):
        write(repo / ".venv" / "pyvenv.cfg", "")
    nested = clone(library, repo / place)
    write(nested / "new.py", 10)
    write(nested / "node_modules" / "y" / "index.js", 1000)
    write(repo / "node_modules" / "z" / "index.js", 1000)

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == ("1", "10 B")
    assert result.layer("small-private") == ("0", "0 B")
    assert place in result.section("Nested repo")
    ignored = result.section("Ignored")
    assert "  node_modules/\n" in ignored
    assert f"  {place}/node_modules/\n" in ignored


def test_repository_in_another_nested_one(repo: Path, library: Path, preview) -> None:
    middle = clone(library, repo / "vendor" / "middle")
    inner = clone(library, middle / "node_modules" / "inner")
    commit(inner, "local.txt", "mine")
    write(inner / "new.py", 10)

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == ("1", "10 B")
    listed = result.section("Nested repo")
    assert "vendor/middle: all commits are on a remote" in listed
    assert "vendor/middle/node_modules/inner: 1 commit on no remote" in listed


def test_repository_without_a_remote_counts_with_its_history(
    repo: Path, preview
) -> None:
    before = preview(repo)
    nested = make_repo(repo / "own", {"large.bin": os.urandom(50 * KB)})
    (nested / "large.bin").unlink()
    git(nested, "commit", "-q", "-a", "-m", "remove it")

    result = preview(repo)

    assert "own: no remote, so all of its history" in result.section("Nested repo")
    size = float(result.layer("history")[1].strip("~ KB"))
    assert before.layer("history")[1].endswith(" B")
    assert 50 <= size < 52


def test_bare_clone_does_not_know_what_its_remote_has(
    repo: Path, library: Path, preview
) -> None:
    commit(library, "second.txt", "2")
    commit(library, "third.txt", "3")
    git(library, "config", "uploadpack.allowFilter", "true")
    options = ("--bare", "--depth=2", "--filter=tree:0")
    git(repo, "clone", "-q", *options, library.as_uri(), "copy.git")

    result = preview(repo)

    text = "copy.git: git doesn't know what its remote has, so all of its history (~"
    assert text in result.section("Nested repo")
    assert "Their commits and unchanged files that are on a remote" not in result.out


def test_repository_without_commits(repo: Path, preview) -> None:
    git(repo, "init", "-q", "new")

    assert "  new: no commits\n" in preview(repo).section("Nested repo")
    write(repo / "new" / "a.txt", "staged")
    git(repo / "new", "add", "a.txt")
    text = "  new: no commits, but stashes or staged content (~"
    assert text in preview(repo).section("Nested repo")


def test_symlink_to_a_repository_is_only_a_symlink(
    repo: Path, library: Path, preview
) -> None:
    (repo / "lib").symlink_to(library)

    result = preview(repo)

    assert result.layer("unsaved")[0] == "1"
    assert "Nested" not in result.out


def test_submodules(repo: Path, library: Path, preview) -> None:
    for name in ("clean", "changed", "deinitialised", "detached"):
        add_submodule(repo, library, name)
    git(repo, "commit", "-q", "-m", "add submodules")
    write(repo / "changed" / "code.py", "edited")
    git(repo / "detached", "checkout", "-q", "--detach")
    commit(repo / "detached", "local.txt", "mine")
    git(repo, "submodule", "deinit", "-q", "deinitialised")

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == ("1", "6 B")
    listed = result.section("Nested repo")
    assert "clean: all commits are on a remote" in listed
    assert "detached: 1 commit on no remote" in listed
    assert "deinitialised" not in listed


def test_commits_of_a_submodule_that_was_removed(
    repo: Path, library: Path, preview
) -> None:
    for name in ("pushed", "unpushed"):
        add_submodule(repo, library, name)
    git(repo, "commit", "-q", "-m", "add submodules")
    commit(repo / "unpushed", "local.txt", "mine")
    git(repo, "add", "unpushed")
    git(repo, "commit", "-q", "-m", "update")
    git(repo, "rm", "-q", "pushed", "unpushed")

    result = preview(repo)

    assert result.code == 0
    listed = result.section("Nested repo")
    assert ".git/modules/unpushed: 1 commit on no remote" in listed
    assert "modules/pushed" not in listed


def test_submodule_whose_git_directory_is_gone(
    repo: Path, library: Path, preview
) -> None:
    add_submodule(repo, library, "sub")
    git(repo, "commit", "-q", "-m", "add submodule")
    shutil.rmtree(repo / ".git" / "modules")
    write(repo / "sub" / "new.py", 10)

    result = preview(repo)

    # As in any repository that git can't use, nothing tells what is unsaved.
    assert result.code == 1
    assert result.layer("small-private")[0] == "4"
    problems = result.section("Problems")
    assert problems.startswith("  sub: ")
    assert "git failed" in problems
    assert problems.count("\n") == 1


def test_bare_repository(repo: Path, library: Path, preview) -> None:
    git(repo, "clone", "-q", "--bare", str(library), "lib.git")
    git(repo / "lib.git", "remote", "remove", "origin")

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == ("0", "0 B")
    assert "lib.git: no remote" in result.section("Nested repo")


def test_loose_files_in_a_bare_repository(repo: Path, library: Path, preview) -> None:
    git(repo, "clone", "-q", "--bare", str(library), "lib.git")
    write(repo / "lib.git" / "notes.md", 10)

    result = preview(repo)

    assert result.code == 0
    assert "lib.git: " in result.section("Notes")
    assert "in no Checkout, so not counted: notes.md" in result.section("Notes")


def test_bare_repository_that_a_tool_keeps_as_a_cache(
    repo: Path, library: Path, preview
) -> None:
    cache = repo / "node_modules" / "cache.git"
    clone(library, cache, "--bare")

    result = preview(repo)

    assert result.code == 0
    assert "Nested" not in result.out
    assert "node_modules/cache.git: a bare repository" in result.section("Notes")


def test_tracked_files_that_look_like_a_bare_repository(
    repo: Path, library: Path, preview
) -> None:
    git(repo, "clone", "-q", "--bare", str(library), "fixture.git")
    git(repo, "add", "-f", "fixture.git")
    git(repo, "commit", "-q", "-m", "add a fixture")

    result = preview(repo)

    assert "Nested" not in result.out


def test_linked_worktrees_of_a_nested_repository(
    tmp_path: Path, repo: Path, library: Path, preview
) -> None:
    nested = clone(library, repo / "lib")
    git(nested, "worktree", "add", "-q", str(repo / "lib-inside"))
    outside = tmp_path / "lib-outside"
    git(nested, "worktree", "add", "-q", str(outside))
    write(repo / "lib-inside" / "new.py", 10)
    write(outside / "new.py", 10)
    commit(outside, "local.txt", "mine")

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == ("1", "10 B")
    assert "Nested repositories: 1," in result.out
    assert "lib: 1 commit on no remote" in result.section("Nested repo")
    assert str(outside) in result.section("Notes")


def test_never_leaves_out_all_of_a_nested_repository(
    repo: Path, library: Path, preview
) -> None:
    clone(library, repo / "first")
    commit(repo / "first", "local.txt", "mine")
    add_submodule(repo, library, "second")
    commit(repo / "second", "local.txt", "mine")
    clone(library, repo / "third")
    write(repo / "third" / "new.py", 10)
    rules = "never first/\nnever /second\nextras third/\n"
    write(repo / ".private-sync-rules", rules)

    result = preview(repo)

    assert result.code == 0
    assert result.layer("extras") == ("1", "10 B")
    listed = result.section("Nested repo")
    assert "third" in listed
    assert "first" not in listed and "second" not in listed
    assert "2 nested repositories left out by a Rule" in result.out


def test_worktree_of_the_project_has_its_own_submodule(
    tmp_path: Path, repo: Path, library: Path, preview
) -> None:
    add_submodule(repo, library, "sub")
    git(repo, "commit", "-q", "-m", "add submodule")
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    allowed = ("-c", "protocol.file.allow=always")
    git(linked, *allowed, "submodule", "--quiet", "update", "--init")
    commit(linked / "sub", "local.txt", "mine")

    result = preview(repo)

    assert "Nested repositories: 2, with 1 commit on no remote" in result.out
    assert "worktree linked, sub: 1 commit" in result.section("Nested repo")


def test_nested_repositories_are_not_projects(
    tmp_path: Path, repo: Path, library: Path, preview
) -> None:
    clone(library, repo / "vendor" / "lib")

    result = preview(tmp_path, "--multi-project")

    assert result.out.count("Project: ") == 2
    assert f"Project: {repo} (" in result.out


def test_explain(repo: Path, library: Path, explain) -> None:
    nested = clone(library, repo / "node_modules" / "lib")
    write(nested / "new.py", 10)
    project = ("--project", str(repo))

    assert explain(nested / "new.py", *project).layer == "unsaved"
    assert explain(nested / "code.py", *project).layer == "history"
    assert explain(nested / ".git" / "HEAD", *project).layer == "history"
    write(repo / ".private-sync-rules", "never node_modules/lib/\n")
    assert explain(nested / "code.py", *project).layer.startswith("none")
    assert explain(nested / ".git" / "HEAD", *project).layer.startswith("none")


def test_tags_of_a_clone_are_no_work_of_the_user(
    repo: Path, library: Path, preview
) -> None:
    git(library, "tag", "-a", "v1", "-m", "version 1")
    clone(library, repo / "lib")

    result = preview(repo)

    assert "lib: all commits are on a remote" in result.section("Nested repo")
