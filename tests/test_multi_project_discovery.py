"""Which Projects `--multi-project` finds under a directory."""

import os
import re
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from project_helpers import Preview, git, make_repo, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.fixture
def code(tmp_path: Path) -> Path:
    directory = tmp_path / "code"
    directory.mkdir()
    return directory


@pytest.fixture
def found(preview: Callable[..., Preview]) -> Callable[..., list[Path]]:
    """The Projects in a preview, in the order in which they were looked at."""

    def run(directory: Path, code: int = 0) -> list[Path]:
        result = preview(directory, "--multi-project")
        assert result.code == code, result.out
        paths = re.findall(r"^Project: (.*) \([a-z ]+\)$", result.out, re.MULTILINE)
        return [Path(path) for path in paths]

    return run


def bare_repo(path: Path, tmp_path: Path) -> Path:
    source = tmp_path / "source"
    if not source.exists():
        make_repo(source, {"a.txt": 10})
    git(tmp_path, "clone", "-q", "--bare", str(source), str(path))
    return path


def fails(directory: Path, capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    assert main(["preview", str(directory), "--multi-project"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


@contextmanager
def closed_directories(code: Path) -> Iterator[None]:
    """Three directories that can't be searched, each with a repository in it."""
    modes = {"closed": 0, "no-list": 0o300, "no-enter": 0o400}
    for name, mode in modes.items():
        make_repo(code / name / "hidden", {"a.txt": 10})
        (code / name).chmod(mode)
    try:
        yield
    finally:
        for name in modes:
            (code / name).chmod(0o700)


def test_project_with_worktrees_beside_it_is_handled_once(code: Path, found) -> None:
    repo = make_repo(code / "m", {"a.txt": 10})
    for name in ("a", "z"):
        git(repo, "worktree", "add", "-q", str(code / name))
    other = make_repo(code / "deep" / "er" / "b", {"a.txt": 10})
    before = tree_state(code)

    assert found(code) == [other, repo]
    assert tree_state(code) == before


def test_worktree_brings_in_a_project_that_is_elsewhere(
    code: Path, tmp_path: Path, found, preview
) -> None:
    repo = make_repo(tmp_path / "elsewhere" / "repo", {"a.txt": 10})
    git(repo, "worktree", "add", "-q", str(code / "linked"))
    write(repo / "new.txt", 300)

    assert found(code) == [repo]
    result = preview(code, "--multi-project")
    assert "main checkout and 1 linked worktree" in result.out
    assert result.layer("unsaved") == ("1", "300 B")


def test_symlink_to_a_repository_does_not_list_it_twice(
    code: Path, tmp_path: Path, found
) -> None:
    repo = make_repo(code / "repo", {"a.txt": 10})
    outside = make_repo(tmp_path / "outside", {"a.txt": 10})
    (code / "again").symlink_to(repo)
    (code / "link").symlink_to(outside)
    (tmp_path / "root").symlink_to(code)

    assert found(code) == [repo, outside]
    assert found(tmp_path / "root") == [repo, outside]


def test_nested_repository_belongs_to_the_outer_project(code: Path, found) -> None:
    repo = make_repo(code / "repo", {"a.txt": 10})
    make_repo(repo / "vendor" / "inner", {"a.txt": 10})

    assert found(code) == [repo]


def test_bare_repositories(code: Path, tmp_path: Path, found) -> None:
    plain = bare_repo(code / "api.git", tmp_path)
    git(plain, "worktree", "add", "-q", str(code / "api-main"), "main")

    assert found(code) == [plain]


@pytest.mark.parametrize("name", [".bare", ".git"])
def test_bare_repository_inside_a_project_directory(
    name: str, code: Path, tmp_path: Path, found
) -> None:
    project = code / "project"
    project.mkdir()
    bare = bare_repo(project / name, tmp_path)
    if name == ".bare":
        write(project / ".git", "gitdir: ./.bare\n")
    git(bare, "worktree", "add", "-q", str(project / "main"), "main")
    git(bare, "worktree", "add", "-q", "-b", "x", str(code / "beside"))
    # This is in no Checkout, so no other Project would save it.
    independent = make_repo(project / "tools" / "own", {"a.txt": 10})

    assert found(code) == [project, independent]


def test_bare_directory_without_a_git_file_beside_it(
    code: Path, tmp_path: Path, found
) -> None:
    (code / "project").mkdir()
    bare = bare_repo(code / "project" / ".bare", tmp_path)
    git(bare, "worktree", "add", "-q", str(code / "project" / "main"), "main")

    assert found(code) == [bare]


def test_worktree_with_a_damaged_git_file_is_not_a_project_of_its_own(
    code: Path, found
) -> None:
    repo = make_repo(code / "repo", {"a.txt": 10})
    git(repo, "worktree", "add", "-q", str(code / "linked"))
    write(code / "linked" / ".git", "junk\n")

    assert found(code, code=1) == [repo]


def test_what_only_some_starting_paths_know_is_put_together(
    code: Path, preview
) -> None:
    """A moved worktree, and a main checkout whose git directory is kept elsewhere."""
    store = code / "store.git"
    main_checkout = code / "main"
    git(code, "init", "-q", f"--separate-git-dir={store}", str(main_checkout))
    write(main_checkout / "a.txt", 10)
    git(main_checkout, "add", "-A")
    git(main_checkout, "commit", "-q", "-m", "initial")
    git(main_checkout, "worktree", "add", "-q", str(code / "a-linked"))
    git(main_checkout, "worktree", "add", "-q", str(code / "before"))
    (code / "before").rename(code / "moved")

    result = preview(code, "--multi-project")

    assert result.code == 0
    assert result.out.count("Project: ") == 1
    assert f"Project: {main_checkout} (git repository)" in result.out
    assert "main checkout and 2 linked worktrees" in result.out


def test_copy_of_a_checkout_is_a_problem(code: Path, preview) -> None:
    repo = make_repo(code / "repo", {"a.txt": 10})
    git(repo, "worktree", "add", "-q", str(code / "linked"))
    shutil.copytree(code / "linked", code / "a-copy")

    result = preview(code, "--multi-project")

    assert result.code == 1
    assert result.out.count("Project: ") == 1
    assert f"{code / 'a-copy'}: its files aren't counted" in result.section("Problems")


def test_content_outside_every_project_is_mentioned(code: Path, preview) -> None:
    make_repo(code / "work" / "repo", {"a.txt": 10})
    write(code / "work" / "todo.txt", 1)
    write(code / "notes" / "deep" / "a.txt", 1)
    write(code / "node_modules" / "a.js", 1)
    write(code / ".DS_Store", 1)
    (code / "empty" / "deeper").mkdir(parents=True)

    result = preview(code, "--multi-project")

    assert result.code == 0
    outside = result.section("In no git repository, so not included").splitlines()
    assert outside == ["  notes/", "  work/todo.txt"]


def test_directories_with_a_built_in_ignore_are_listed(
    code: Path, tmp_path: Path, preview, capsys: pytest.CaptureFixture[str]
) -> None:
    make_repo(code / "build" / "hidden", {"a.txt": 10})
    make_repo(code / "work" / "dist" / "hidden", {"a.txt": 10})

    error = fails(code, capsys)
    assert "no git repository" in error
    for name in ("build/", "work/dist/"):
        assert f"\n  {name}\n" in error

    # What a repository has in such a directory is up to its own preview.
    make_repo(code / "work" / "repo", {"build/a.txt": 10})
    bare = bare_repo(code / "beside" / ".bare", tmp_path)
    write(bare.parent / ".git", "gitdir: ./.bare\n")
    make_repo(bare.parent / "node_modules" / "hidden", {"a.txt": 10})

    result = preview(code, "--multi-project")

    assert result.code == 0
    listed = result.section("Not searched because of a built-in ignore").splitlines()
    assert listed == ["  beside/node_modules/", "  build/", "  work/dist/"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_directories_that_cannot_be_searched_are_listed(code: Path, preview) -> None:
    make_repo(code / "repo", {"a.txt": 10})
    with closed_directories(code):
        results = [preview(code, "--multi-project") for _ in range(2)]

    for result in results:
        assert (result.code, result.section("Problems")) == (0, "")
        listed = result.section("Directories that can't be searched").splitlines()
        assert [line.split(":")[0].strip() for line in listed] == [
            "closed",
            "no-enter",
            "no-list",
        ]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_nothing_found_beside_directories_that_cannot_be_searched(
    code: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with closed_directories(code):
        error = fails(code, capsys)

    assert "there is no git repository under" in error
    for name in ("closed", "no-enter", "no-list"):
        assert f"{name}: Permission denied" in error


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_search_root_that_cannot_be_read(
    code: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_repo(code / "repo", {"a.txt": 10})
    code.chmod(0o300)
    try:
        assert "can't read" in fails(code, capsys)
    finally:
        code.chmod(0o700)


# Directories that can't be used.


def test_directory_that_is_a_project_itself(
    code: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(code / "repo", {"a.txt": 10})
    git(repo, "worktree", "add", "-q", str(code / "linked"))

    for path in (repo, code / "linked", bare_repo(code / "bare", tmp_path)):
        assert "without --multi-project" in fails(path, capsys)


def test_nothing_found(
    code: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(code / "notes" / "a.txt", 1)

    assert "no git repository" in fails(code, capsys)
    assert "No such file" in fails(tmp_path / "missing", capsys)
    assert "Not a directory" in fails(code / "notes" / "a.txt", capsys)


def test_git_that_is_not_installed_is_reported_once(
    code: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("a", "b"):
        make_repo(code / name, {"a.txt": 10})
    monkeypatch.setenv("PATH", "")

    assert fails(code, capsys).count("git isn't installed") == 1
