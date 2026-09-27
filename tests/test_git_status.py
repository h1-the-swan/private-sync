import shutil
import subprocess
from pathlib import Path

import pytest

from private_sync.git_status import find_uncommitted_content
from private_sync.planner import build_sync_plan, summary_data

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
    """A Repo whose `files` are committed and pushed to a bare remote."""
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


def test_committed_content_is_trimmed_before_larger_uncommitted_file(
    tmp_path: Path,
) -> None:
    repo = _repo_with_upstream(tmp_path, {"committed.bin": 500 * 1024})
    _write_bytes(repo / "untracked.bin", 700 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, max_file_mb=1)

    trimmed = plan.exclusions_in("trimmed")
    assert [(item.path, item.content) for item in trimmed] == [
        ("committed.bin", "committed")
    ]
    assert plan.included_bytes == 700 * 1024
    assert plan.git_warning is None


def test_uncommitted_content_is_trimmed_only_after_all_committed_content(
    tmp_path: Path,
) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.bin": 300 * 1024, "b.bin": 200 * 1024})
    _write_bytes(repo / "big-local.bin", 700 * 1024)
    _write_bytes(repo / "small-local.bin", 400 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, max_file_mb=1)

    trimmed = [(item.path, item.content) for item in plan.exclusions_in("trimmed")]
    assert sorted(trimmed) == [
        ("a.bin", "committed"),
        ("b.bin", "committed"),
        ("big-local.bin", "uncommitted"),
    ]


def test_soft_limit_recovers_uncommitted_content_first(tmp_path: Path) -> None:
    mb = 1024 * 1024
    repo = _repo_with_upstream(tmp_path, {"committed.bin": 6 * mb})
    _write_bytes(repo / "local.bin", 7 * mb)

    plan = build_sync_plan(repo, max_total_mb=10)

    assert plan.thresholds.max_file_bytes == 5 * mb
    oversized = [(item.path, item.content) for item in plan.exclusions_in("oversized")]
    assert oversized == [("committed.bin", "committed")]
    assert plan.included_bytes == 7 * mb


def test_soft_limit_recovers_committed_content_when_uncommitted_does_not_fit(
    tmp_path: Path,
) -> None:
    mb = 1024 * 1024
    repo = _repo_with_upstream(tmp_path, {"committed.bin": 6 * mb})
    _write_bytes(repo / "local.bin", 11 * mb)

    plan = build_sync_plan(repo, max_total_mb=10)

    oversized = [(item.path, item.content) for item in plan.exclusions_in("oversized")]
    assert oversized == [("local.bin", "uncommitted")]
    assert plan.included_bytes == 6 * mb


def test_gitignored_and_untracked_files_are_uncommitted(tmp_path: Path) -> None:
    repo = _repo_with_upstream(
        tmp_path, {"tracked.txt": 10, ".gitignore": 0, "sub/kept.txt": 10}
    )
    (repo / ".gitignore").write_text("data/\n*.log\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "ignore data")
    _git(repo, "push", "-q")
    _write_bytes(repo / "data" / "deep" / "table.csv", 10)
    _write_bytes(repo / "run.log", 10)
    _write_bytes(repo / "notes" / "draft.md", 10)

    content = find_uncommitted_content(repo)

    assert content.contains("data/deep/table.csv")
    assert content.contains("run.log")
    assert content.contains("notes/draft.md")
    assert not content.contains("tracked.txt")
    assert not content.contains("sub/kept.txt")
    assert not content.contains("data-other.txt")


def test_modified_and_renamed_tracked_files_are_uncommitted(tmp_path: Path) -> None:
    repo = _repo_with_upstream(
        tmp_path, {"edited.txt": 10, "moved.txt": 10, "same.txt": 10}
    )
    (repo / "edited.txt").write_text("changed", encoding="utf-8")
    _git(repo, "mv", "moved.txt", "renamed.txt")

    content = find_uncommitted_content(repo)

    assert content.paths == {"edited.txt", "renamed.txt"}
    assert not content.contains("same.txt")


def test_nested_repository_is_uncommitted_as_a_whole(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"top.txt": 10})
    nested = repo / "vendor" / "lib"
    subprocess.run(["git", "init", "-q", str(nested)], check=True, capture_output=True)
    _write_bytes(nested / "code.py", 10)
    _git(nested, "add", "-A")
    _git(nested, "commit", "-q", "-m", "nested")

    content = find_uncommitted_content(repo)

    assert content.contains("vendor/lib/code.py")
    assert not content.contains("top.txt")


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


def test_clean_submodule_is_committed(tmp_path: Path) -> None:
    repo, _submodule = _repo_with_submodule(tmp_path)

    content = find_uncommitted_content(repo)

    assert not content.contains("sub/lib.py")


def test_modified_submodule_is_uncommitted_as_a_whole(tmp_path: Path) -> None:
    repo, submodule = _repo_with_submodule(tmp_path)
    (submodule / "lib.py").write_text("changed", encoding="utf-8")

    content = find_uncommitted_content(repo)

    assert content.contains("sub/lib.py")
    assert not content.contains("top.txt")


def test_submodule_moved_by_unpushed_commit_is_uncommitted(tmp_path: Path) -> None:
    repo, submodule = _repo_with_submodule(tmp_path)
    _write_bytes(submodule / "new.py", 10)
    _git(submodule, "add", "-A")
    _git(submodule, "commit", "-q", "-m", "local only")
    _git(repo, "commit", "-q", "-am", "bump submodule")

    content = find_uncommitted_content(repo)

    assert content.contains("sub/new.py")
    assert not content.contains("top.txt")


def test_file_in_unpushed_commit_is_uncommitted_until_pushed(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.txt": 10, "b.txt": 10})
    (repo / "a.txt").write_text("new", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "local change")

    before = find_uncommitted_content(repo)
    _git(repo, "push", "-q")
    after = find_uncommitted_content(repo)

    assert before.contains("a.txt")
    assert not before.contains("b.txt")
    assert not after.contains("a.txt")


def test_detached_head_counts_all_history_as_uncommitted(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.txt": 10, "dir/b.txt": 10})
    _git(repo, "checkout", "-q", "--detach")

    content = find_uncommitted_content(repo)

    assert content.contains("a.txt")
    assert content.contains("dir/b.txt")
    assert content.warning is None


def test_gone_upstream_counts_all_history_as_uncommitted(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.txt": 10})
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")

    content = find_uncommitted_content(repo)

    assert content.contains("a.txt")
    assert content.warning is None


def test_branch_without_upstream_counts_all_history_as_uncommitted(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    _write_bytes(repo / "a.txt", 10)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "only local")

    content = find_uncommitted_content(repo)

    assert content.contains("a.txt")
    assert content.warning is None


def test_repository_without_commits_is_handled(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    _write_bytes(repo / "a.txt", 10)

    content = find_uncommitted_content(repo)

    assert content.contains("a.txt")
    assert content.warning is None


def test_plain_directory_is_all_uncommitted_without_warning(tmp_path: Path) -> None:
    _write_bytes(tmp_path / "plain" / "a.txt", 10)

    content = find_uncommitted_content(tmp_path / "plain")

    assert content.everything
    assert content.warning is None


def test_missing_git_makes_everything_uncommitted_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo_with_upstream(tmp_path, {"a.bin": 700 * 1024})
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))

    content = find_uncommitted_content(repo)
    plan = build_sync_plan(repo, max_total_mb=1)
    data = summary_data(plan, "laptop", tmp_path / "target")

    assert content.everything
    assert content.warning and "git" in content.warning
    assert data["git_warning"] == content.warning


def test_summary_records_content_of_size_exclusions(tmp_path: Path) -> None:
    repo = _repo_with_upstream(tmp_path, {"committed.bin": 2 * 1024 * 1024})
    _write_bytes(repo / "local.bin", 900 * 1024)
    _write_bytes(repo / "node_modules" / "x.js", 10)

    data = summary_data(
        build_sync_plan(repo, max_total_mb=0.5, max_file_mb=1),
        "laptop",
        tmp_path / "target",
    )

    assert [(e["path"], e["content"]) for e in data["oversized"]] == [
        ("committed.bin", "committed")
    ]
    assert [(e["path"], e["content"]) for e in data["trimmed"]] == [
        ("local.bin", "uncommitted")
    ]
    assert all(entry["content"] is None for entry in data["ignored"])
    assert data["git_warning"] is None
