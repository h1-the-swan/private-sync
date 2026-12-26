import os
import shutil
import subprocess
from pathlib import Path

import pytest

from private_sync.git_status import GitError, git_status

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep the user's git config (signing, hooks, default branch) out of the tests.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _write_bytes(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def _repo_with_upstream(tmp_path: Path, files: dict[str, int]) -> Path:
    """A repository whose `files` are committed and pushed to a bare remote."""
    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    subprocess.run(
        ["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True
    )
    for name, size in files.items():
        _write_bytes(repo / name, size)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def test_ignored_and_untracked_files_are_reported(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"tracked.txt": 10, "sub/kept.txt": 10})
    (repo / ".gitignore").write_text("data/\n*.log\n", encoding="utf-8")
    _write_bytes(repo / "data" / "deep" / "table.csv", 10)
    _write_bytes(repo / "run.log", 10)
    _write_bytes(repo / "notes" / "draft.md", 10)

    assert git_status(repo) == {
        ".gitignore": "??",
        "notes/draft.md": "??",
        "data/": "!!",
        "run.log": "!!",
    }


def test_modified_and_renamed_files_are_reported(tmp_path: Path) -> None:
    repo = _repo_with_upstream(
        tmp_path, {"edited.txt": 10, "moved.txt": 11, "same.txt": 12}
    )
    _git(repo, "mv", "moved.txt", "a-renamed.txt")
    (repo / "edited.txt").write_text("changed", encoding="utf-8")

    assert git_status(repo) == {"a-renamed.txt": "R ", "edited.txt": " M"}


def test_nested_repository_is_one_entry(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"top.txt": 10})
    nested = repo / "vendor" / "lib"
    subprocess.run(["git", "init", "-q", str(nested)], check=True, capture_output=True)
    _write_bytes(nested / "code.py", 10)
    _git(nested, "add", "-A")
    _git(nested, "commit", "-q", "-m", "nested")

    assert git_status(repo) == {"vendor/lib/": "??"}


def _repo_with_submodule(tmp_path: Path) -> tuple[Path, Path]:
    library = tmp_path / "library"
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(library)],
        check=True,
        capture_output=True,
    )
    _write_bytes(library / "lib.py", 10)
    _git(library, "add", "-A")
    _git(library, "commit", "-q", "-m", "library")
    repo = _repo_with_upstream(tmp_path, {"top.txt": 10})
    _git(
        repo,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(library),
        "sub",
    )
    _git(repo, "commit", "-q", "-m", "add submodule")
    _git(repo, "push", "-q")
    return repo, repo / "sub"


def test_submodule_is_reported_only_when_modified(tmp_path: Path) -> None:
    repo, submodule = _repo_with_submodule(tmp_path)

    before = git_status(repo)
    (submodule / "lib.py").write_text("changed", encoding="utf-8")

    assert before == {}
    assert git_status(repo) == {"sub": " M"}


def test_repository_without_commits_is_handled(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    _write_bytes(repo / "a.txt", 10)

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
    _write_bytes(repo / "new.txt", 10)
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
