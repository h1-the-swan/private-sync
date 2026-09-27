import json
from pathlib import Path

import pytest

from private_sync.planner import (
    build_sync_plan,
    discover_repos,
    oversized_report_text,
    summary_data,
    summary_text,
    write_summary,
    write_summary_json,
)


def _write_bytes(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_build_sync_plan_excludes_large_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "small.txt", 100)
    _write_bytes(repo / "large.bin", 2 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, max_file_mb=1)

    excluded_paths = {item.path for item in plan.exclusions}
    assert "large.bin" in excluded_paths
    assert plan.included_bytes <= plan.thresholds.max_total_bytes


def test_build_sync_plan_excludes_large_directory(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "bigdir" / "a.bin", 2 * 1024 * 1024)
    _write_bytes(repo / "small.txt", 200)

    plan = build_sync_plan(repo, max_total_mb=10, max_dir_mb=1)

    assert any(
        item.kind == "directory" and item.path == "bigdir" for item in plan.exclusions
    )


def test_build_sync_plan_considers_only_leaf_directories(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "parent" / "leaf" / "a.bin", 2 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=10, max_dir_mb=1)

    excluded_dirs = {item.path for item in plan.exclusions if item.kind == "directory"}
    assert "parent/leaf" in excluded_dirs
    assert "parent" not in excluded_dirs


def test_write_summary_creates_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.txt", 100)

    plan = build_sync_plan(repo)
    summary_path = write_summary(plan)

    assert summary_path.exists()
    assert summary_path.parent.name == ".private-sync"
    assert summary_path.name == "summary.txt"
    content = summary_path.read_text(encoding="utf-8")
    assert "private-sync summary" in content
    assert "[default_ignored]" in content
    assert "[other_exclusions]" in content


def test_default_ignored_directories_are_recorded(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "node_modules" / "pkg" / "index.js", 1024)
    _write_bytes(repo / "src" / "main.py", 256)

    plan = build_sync_plan(repo)

    assert any(
        item.kind == "ignored-directory" and item.path == "node_modules"
        for item in plan.exclusions
    )
    assert all(item.path != "node_modules/pkg/index.js" for item in plan.exclusions)


def test_default_ignore_matches_venv_variant_directories(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / ".venv-py39" / "lib" / "x.so", 1024)
    _write_bytes(repo / "src" / "main.py", 256)

    plan = build_sync_plan(repo)

    assert any(
        item.kind == "ignored-directory" and item.path == ".venv-py39"
        for item in plan.exclusions
    )
    assert all(item.path != ".venv-py39/lib/x.so" for item in plan.exclusions)


def test_private_sync_ignore_overrides_defaults(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".private-sync-ignore").write_text("cache/\n", encoding="utf-8")
    _write_bytes(repo / ".venv" / "ignored-by-default-if-enabled" / "x", 1024)
    _write_bytes(repo / "cache" / "ignored-by-override" / "x", 512)

    plan = build_sync_plan(repo)

    # Custom file replaces defaults: .venv is no longer auto-ignored unless configured.
    assert not any(item.path == ".venv" for item in plan.exclusions)
    assert any(item.path == "cache" for item in plan.exclusions)
    assert plan.ignore_source == ".private-sync-ignore"


def test_write_summary_json_creates_valid_structure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.txt", 128)

    plan = build_sync_plan(repo)
    summary_json_path = write_summary_json(plan)

    assert summary_json_path.exists()
    payload = json.loads(summary_json_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.0"
    assert payload["ignore_rules"]["source"] in {"defaults", ".private-sync-ignore"}
    assert isinstance(payload["exclusions"], list)


def test_summary_has_separate_default_and_other_sections(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "node_modules" / "pkg" / "index.js", 256)
    _write_bytes(repo / "large.bin", 2 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, max_file_mb=1)
    text = summary_text(plan)

    assert "[default_ignored]" in text
    assert "[other_exclusions]" in text
    assert "node_modules" in text
    assert "large.bin" in text


def test_summary_text_always_includes_human_fields(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.txt", 128)

    plan = build_sync_plan(repo)
    text = summary_text(plan)

    assert "human_total_scanned=128B" in text
    assert "human_included=128B" in text


def test_summary_data_always_includes_human_fields(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.txt", 128)

    plan = build_sync_plan(repo)
    data = summary_data(plan)

    assert data["totals"]["human_total_scanned"] == "128B"
    assert "human_max_total" in data["thresholds"]


def test_dynamic_thresholds_recover_soft_exclusions_to_fit_closer(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.bin", 6 * 1024 * 1024)
    _write_bytes(repo / "b.bin", 4 * 1024 * 1024)
    _write_bytes(repo / "c.bin", 4 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=10)

    assert plan.included_bytes == 10 * 1024 * 1024
    assert not any(item.path == "a.bin" for item in plan.exclusions)


def test_build_sync_plan_bypass_includes_everything_when_under_budget(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "small.txt", 100)
    _write_bytes(repo / "bigdir" / "a.bin", 2 * 1024 * 1024)

    plan = build_sync_plan(
        repo,
        max_total_mb=10,
        max_file_mb=1,
        max_dir_mb=1,
        bypass_size_exclusions=True,
    )

    assert plan.included_bytes == plan.total_scanned_bytes
    assert all(item.kind == "ignored-directory" for item in plan.exclusions)
    assert not any(item.path in {"bigdir", "small.txt"} for item in plan.exclusions)
    assert plan.oversized is False
    assert plan.largest_files == []
    assert plan.largest_directories == []
    assert plan.estimated_compressed_bytes is None


def test_build_sync_plan_bypass_still_honors_pattern_ignores(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "node_modules" / "pkg" / "index.js", 1024)
    _write_bytes(repo / "small.txt", 100)

    plan = build_sync_plan(repo, bypass_size_exclusions=True)

    assert any(
        item.kind == "ignored-directory" and item.path == "node_modules"
        for item in plan.exclusions
    )
    assert plan.total_scanned_bytes == 100
    assert plan.included_bytes == 100


def test_build_sync_plan_bypass_marks_oversized_and_populates_largest(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "parent" / "leaf" / "a.bin", 6 * 1024 * 1024)
    _write_bytes(repo / "small.txt", 200)

    plan = build_sync_plan(repo, max_total_mb=1, bypass_size_exclusions=True)

    assert plan.oversized is True
    assert plan.included_bytes == plan.total_scanned_bytes
    assert plan.largest_files
    assert plan.largest_files[0].path == "parent/leaf/a.bin"
    assert plan.largest_directories
    assert plan.largest_directories[0].path == "parent/leaf"
    sizes = [item.size_bytes for item in plan.largest_files]
    assert sizes == sorted(sizes, reverse=True)


def test_oversized_report_text_includes_totals_and_top_contributors(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "parent" / "leaf" / "a.bin", 6 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, bypass_size_exclusions=True)
    text = oversized_report_text(plan)

    assert f"repo={plan.repo_path}" in text
    assert f"total_scanned_bytes={plan.total_scanned_bytes}" in text
    assert f"max_total_bytes={plan.thresholds.max_total_bytes}" in text
    assert f"estimated_compressed_bytes={plan.estimated_compressed_bytes}" in text
    assert "human_total_scanned=" in text
    assert "human_max_total=" in text
    assert "human_estimated_compressed=" in text
    assert "[largest_files]" in text
    assert "[largest_directories]" in text
    assert "parent/leaf/a.bin" in text
    assert "parent/leaf" in text


def test_build_sync_plan_bypass_estimates_compressed_size_by_extension(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "data.txt", 5 * 1024 * 1024)
    _write_bytes(repo / "archive.jar", 5 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, bypass_size_exclusions=True)

    assert plan.oversized is True
    expected = int(5 * 1024 * 1024 * 0.3 + 5 * 1024 * 1024 * 0.98)
    assert plan.estimated_compressed_bytes == expected
    assert plan.estimated_compressed_bytes < plan.total_scanned_bytes


def test_discover_repos_finds_repos_at_depth_one_and_three(tmp_path: Path) -> None:
    shallow = tmp_path / "shallow"
    deep = tmp_path / "a" / "b" / "deep"
    (shallow / ".git").mkdir(parents=True)
    (deep / ".git").mkdir(parents=True)

    assert discover_repos(tmp_path) == [deep, shallow]


def test_discover_repos_does_not_return_repo_nested_in_repo(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    (outer / ".git").mkdir(parents=True)
    (outer / "vendor" / "inner" / ".git").mkdir(parents=True)

    assert discover_repos(tmp_path) == [outer]


def test_discover_repos_skips_default_ignored_directories(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / ".git").mkdir(parents=True)

    assert discover_repos(tmp_path) == [repo]


def test_discover_repos_finds_repo_named_like_ignored_directory(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "build"
    (repo / ".git").mkdir(parents=True)

    assert discover_repos(tmp_path) == [repo]


def test_discover_repos_accepts_git_file(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")

    assert discover_repos(tmp_path) == [worktree]


def test_discover_repos_rejects_repos_root_that_is_a_repo(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()

    with pytest.raises(ValueError, match="without --multi-repo"):
        discover_repos(tmp_path)


def test_discover_repos_returns_symlinked_repo_once(tmp_path: Path) -> None:
    repo = tmp_path / "a"
    (repo / ".git").mkdir(parents=True)
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "link").symlink_to(repo, target_is_directory=True)

    assert discover_repos(tmp_path) == [repo]
