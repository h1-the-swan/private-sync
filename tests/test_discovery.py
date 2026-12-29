from pathlib import Path

import pytest

from private_sync.discovery import discover_repos, is_repo
from private_sync.errors import CodedError


def test_discover_repos_finds_repos_at_depth_one_and_three(tmp_path: Path) -> None:
    shallow = tmp_path / "shallow"
    deep = tmp_path / "a" / "b" / "deep"
    (shallow / ".git").mkdir(parents=True)
    (deep / ".git").mkdir(parents=True)

    assert discover_repos(tmp_path).repos == [deep, shallow]


def test_discover_repos_does_not_return_repo_nested_in_repo(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    (outer / ".git").mkdir(parents=True)
    (outer / "vendor" / "inner" / ".git").mkdir(parents=True)

    assert discover_repos(tmp_path).repos == [outer]


def test_discover_repos_skips_default_ignored_directories(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / ".git").mkdir(parents=True)

    assert discover_repos(tmp_path).repos == [repo]


def test_discover_repos_finds_repo_named_like_ignored_directory(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "build"
    (repo / ".git").mkdir(parents=True)

    assert discover_repos(tmp_path).repos == [repo]


def test_discover_repos_accepts_git_file(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")

    assert discover_repos(tmp_path).repos == [worktree]


def test_discover_repos_rejects_repos_root_that_is_a_repo(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()

    with pytest.raises(CodedError, match="without --multi-project"):
        discover_repos(tmp_path)


def test_discover_repos_returns_symlinked_repo_once(tmp_path: Path) -> None:
    repo = tmp_path / "a"
    (repo / ".git").mkdir(parents=True)
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "link").symlink_to(repo, target_is_directory=True)

    assert discover_repos(tmp_path).repos == [repo]


def test_plain_directory_inside_a_repository_is_not_a_repo(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "plain").mkdir()

    assert is_repo(tmp_path)
    assert not is_repo(tmp_path / "plain")


def test_discover_repos_skips_target_only_beside_a_build_file(tmp_path: Path) -> None:
    for name in ("crate/target/package/dep", "plain/target/repo", "maven/target"):
        (tmp_path / name / ".git").mkdir(parents=True)
    (tmp_path / "crate" / "Cargo.toml").touch()
    (tmp_path / "maven" / "pom.xml").touch()

    found = discover_repos(tmp_path).repos

    assert found == [tmp_path / "maven" / "target", tmp_path / "plain/target/repo"]


def test_discover_repos_searches_env_unless_it_is_a_virtualenv(tmp_path: Path) -> None:
    ordinary = tmp_path / "env" / "repo"
    (ordinary / ".git").mkdir(parents=True)
    (tmp_path / "venv" / "src" / "pkg" / ".git").mkdir(parents=True)
    (tmp_path / "venv" / "pyvenv.cfg").touch()

    assert discover_repos(tmp_path).repos == [ordinary]
