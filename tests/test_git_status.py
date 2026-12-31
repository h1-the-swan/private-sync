import os
import shutil
import subprocess
from pathlib import Path

import pytest
from project_helpers import git, make_repo, write

from private_sync.git_status import GitError, git_status, run_git

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _repo_with_upstream(tmp_path: Path, files: dict[str, int]) -> Path:
    """A repository whose `files` are committed and pushed to a bare remote."""
    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    subprocess.run(
        ["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True
    )
    make_repo(repo, files)
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def test_ignored_and_untracked_files_are_reported(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"tracked.txt": 10, "sub/kept.txt": 10})
    (repo / ".gitignore").write_text("data/\n*.log\n", encoding="utf-8")
    write(repo / "data" / "deep" / "table.csv", 10)
    write(repo / "run.log", 10)
    write(repo / "notes" / "draft.md", 10)

    assert git_status(repo) == {
        ".gitignore": "??",
        "notes/draft.md": "??",
        "data/": "!!",
        "run.log": "!!",
    }


def test_a_rename_is_reported_as_a_deletion_and_an_addition(tmp_path: Path) -> None:
    repo = _repo_with_upstream(
        tmp_path, {"edited.txt": 10, "moved.txt": 11, "same.txt": 12}
    )
    git(repo, "mv", "moved.txt", "a-renamed.txt")
    (repo / "edited.txt").write_text("changed", encoding="utf-8")

    assert git_status(repo) == {
        "a-renamed.txt": "A ",
        "edited.txt": " M",
        "moved.txt": "D ",
    }


def test_nested_repository_is_one_entry(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"top.txt": 10})
    nested = repo / "vendor" / "lib"
    subprocess.run(["git", "init", "-q", str(nested)], check=True, capture_output=True)
    write(nested / "code.py", 10)
    git(nested, "add", "-A")
    git(nested, "commit", "-q", "-m", "nested")

    assert git_status(repo) == {"vendor/lib/": "??"}


def _repo_with_submodule(tmp_path: Path) -> tuple[Path, Path]:
    library = make_repo(tmp_path / "library", {"lib.py": 10})
    repo = _repo_with_upstream(tmp_path, {"top.txt": 10})
    git(
        repo,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(library),
        "sub",
    )
    git(repo, "commit", "-q", "-m", "add submodule")
    git(repo, "push", "-q")
    return repo, repo / "sub"


def test_changes_in_a_submodule_are_not_reported(tmp_path: Path) -> None:
    repo, submodule = _repo_with_submodule(tmp_path)

    (submodule / "lib.py").write_text("changed", encoding="utf-8")

    assert git_status(repo) == {}


def test_repository_without_commits_is_handled(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    write(repo / "a.txt", 10)

    assert git_status(repo) == {"a.txt": "??"}


def test_missing_git_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.txt": 10})
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))

    with pytest.raises(GitError, match="could not run git"):
        git_status(repo)


def test_rejected_git_directory_raises(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.txt": 10})
    (repo / ".git" / "config").write_text("not a config", encoding="utf-8")

    with pytest.raises(GitError, match="failed"):
        git_status(repo)


def test_git_hook_environment_does_not_redirect_the_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.txt": 10})
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True, capture_output=True)
    write(repo / "new.txt", 10)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))

    assert git_status(repo) == {"new.txt": "??"}


def test_index_is_left_unchanged(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.txt": 10})
    # A changed modification time is what makes a plain `git status` refresh the index.
    os.utime(repo / "a.txt", (1, 1))
    index = (repo / ".git" / "index").read_bytes()

    assert git_status(repo) == {}
    assert (repo / ".git" / "index").read_bytes() == index


def test_missing_objects_are_not_fetched(tmp_path: Path) -> None:
    source = make_repo(tmp_path / "source", {"a.txt": 10})
    git(source, "config", "uploadpack.allowFilter", "true")
    clone = tmp_path / "clone"
    git(
        tmp_path,
        *("clone", "-q", "--no-checkout", "--filter=blob:none"),
        *(source.as_uri(), str(clone)),
    )

    with pytest.raises(GitError):
        run_git(clone, "cat-file", "blob", "HEAD:a.txt")
