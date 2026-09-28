import json
import random
from pathlib import Path

import pytest

from private_sync.planner import (
    SyncPlan,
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


def test_directories_are_never_excluded_by_size(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    for index in range(20):
        _write_bytes(repo / "many" / f"f{index}.txt", 100 * 1024)
    _write_bytes(repo / "mixed" / "big.bin", 3 * 1024 * 1024)
    _write_bytes(repo / "mixed" / "small.txt", 100)

    plan = build_sync_plan(repo, max_total_mb=2, max_file_mb=1)

    assert all(item.path_type == "file" for item in plan.exclusions_in("oversized"))
    assert all(item.path_type == "file" for item in plan.exclusions_in("trimmed"))
    excluded = {item.path for item in plan.exclusions}
    assert "mixed/big.bin" in excluded
    assert "mixed/small.txt" not in excluded
    assert not any(path.startswith("many/") for path in excluded)


def _assert_largest_first(repo: Path, plan: SyncPlan, hard_limit: bool) -> None:
    sizes = {
        path.relative_to(repo).as_posix(): path.stat().st_size
        for path in repo.rglob("*")
        if path.is_file() and ".git" not in path.parts
    }
    limit = plan.thresholds.max_file_bytes
    budget = plan.thresholds.max_total_bytes
    excluded = {item.path for item in plan.exclusions}
    trimmed = [item.size_bytes for item in plan.exclusions_in("trimmed")]
    oversized = [item.size_bytes for item in plan.exclusions_in("oversized")]
    included = {path: size for path, size in sizes.items() if path not in excluded}
    below_limit = [size for size in included.values() if size <= limit]

    assert plan.included_bytes == sum(included.values())
    assert plan.included_bytes <= budget
    assert all(size > limit for size in oversized)
    if trimmed:
        # Trimming stops as soon as the rest fits, and never passes over a larger file.
        assert plan.included_bytes + min(trimmed) > budget
        assert max(below_limit, default=0) <= min(trimmed)
    if hard_limit:
        assert all(size <= limit for size in included.values())
    elif oversized:
        # Soft Limit recovery stops only when the next Oversized file doesn't fit.
        assert plan.included_bytes + min(oversized) > budget


def _sparse_file(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.truncate(size)


@pytest.mark.parametrize("hard_limit", [False, True])
def test_every_included_file_is_no_larger_than_every_trimmed_file(
    tmp_path: Path, hard_limit: bool
) -> None:
    # A 20MB Size Budget gives a 5MB Soft Limit; files go up to 8MB so some are
    # Oversized. Sparse files keep this fast.
    trimmed_runs = 0
    recovered_runs = 0
    for seed in range(40):
        rng = random.Random(seed)
        repo = tmp_path / f"repo{seed}"
        (repo / ".git").mkdir(parents=True)
        for index in range(rng.randint(2, 25)):
            folder = rng.choice(["", "a/", "a/b/", "c/"])
            _sparse_file(
                repo / f"{folder}f{index}.bin", rng.randint(0, 8 * 1024) * 1024
            )

        plan = build_sync_plan(
            repo, max_total_mb=20, max_file_mb=5 if hard_limit else None
        )

        _assert_largest_first(repo, plan, hard_limit)
        excluded = {item.path for item in plan.exclusions}
        trimmed_runs += bool(plan.exclusions_in("trimmed"))
        recovered_runs += any(
            path.stat().st_size > plan.thresholds.max_file_bytes
            for path in repo.rglob("*.bin")
            if path.relative_to(repo).as_posix() not in excluded
        )

    assert trimmed_runs >= 5
    if not hard_limit:
        assert recovered_runs >= 5


def test_hard_limit_of_zero_is_honoured(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.txt", 10)
    (repo / "empty.txt").write_bytes(b"")

    plan = build_sync_plan(repo, max_total_mb=10, max_file_mb=0)

    assert plan.thresholds.max_file_bytes == 0
    assert [item.path for item in plan.exclusions_in("oversized")] == ["a.txt"]
    assert plan.included_bytes == 0


def test_soft_limit_recovers_oversized_files_smallest_first(tmp_path: Path) -> None:
    # A 10MB Size Budget gives a 5MB Soft Limit.
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "small.txt", 1024 * 1024)
    _write_bytes(repo / "medium.bin", 5 * 1024 * 1024 + 512 * 1024)
    _write_bytes(repo / "large.bin", 8 * 1024 * 1024 + 512 * 1024)

    plan = build_sync_plan(repo, max_total_mb=10)

    # large.bin alone would fill the budget more tightly, but recovery goes smallest
    # first and medium.bin leaves no room for it.
    assert [item.path for item in plan.exclusions_in("oversized")] == ["large.bin"]
    assert "Soft Limit" in plan.exclusions_in("oversized")[0].reason
    assert plan.included_bytes == 1024 * 1024 + 5 * 1024 * 1024 + 512 * 1024


def test_soft_limit_recovery_stops_at_first_file_that_does_not_fit(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.bin", 6 * 1024 * 1024)
    _write_bytes(repo / "b.bin", 4 * 1024 * 1024)
    _write_bytes(repo / "c.bin", 4 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=10)

    assert [item.path for item in plan.exclusions_in("oversized")] == ["a.bin"]
    assert plan.exclusions_in("trimmed") == []
    assert plan.included_bytes == 8 * 1024 * 1024


def test_hard_limit_is_never_recovered(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "big.bin", 2 * 1024 * 1024)
    _write_bytes(repo / "small.txt", 100)

    plan = build_sync_plan(repo, max_total_mb=10, max_file_mb=1)

    oversized = plan.exclusions_in("oversized")
    assert [item.path for item in oversized] == ["big.bin"]
    assert "Hard Limit" in oversized[0].reason
    assert plan.included_bytes == 100


def test_write_summary_creates_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.txt", 100)

    plan = build_sync_plan(repo)
    summary_path = write_summary(plan, "laptop", tmp_path / "target")

    assert summary_path.exists()
    assert summary_path.parent.name == ".private-sync"
    assert summary_path.name == "summary.txt"
    content = summary_path.read_text(encoding="utf-8")
    assert "private-sync summary" in content
    assert "[ignored]" in content
    assert "[oversized]" in content
    assert "[trimmed]" in content


def test_default_ignored_directories_are_recorded(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "node_modules" / "pkg" / "index.js", 1024)
    _write_bytes(repo / "src" / "main.py", 256)

    plan = build_sync_plan(repo)

    assert any(
        item.category == "ignored"
        and item.path_type == "directory"
        and item.path == "node_modules"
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
        item.category == "ignored"
        and item.path_type == "directory"
        and item.path == ".venv-py39"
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
    summary_json_path = write_summary_json(plan, "laptop", tmp_path / "target")

    assert summary_json_path.exists()
    payload = json.loads(summary_json_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "2.0"
    assert payload["ignore_rules"]["source"] in {"defaults", ".private-sync-ignore"}
    assert isinstance(payload["exclusions"], list)


def _section(text: str, name: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index(f"[{name}]") + 1
    end = next(
        (i for i in range(start, len(lines)) if lines[i].startswith("[")), len(lines)
    )
    return [line for line in lines[start:end] if line]


def test_summary_has_ignored_oversized_and_trimmed_sections(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "node_modules" / "pkg" / "index.js", 256)
    _write_bytes(repo / "large.bin", 2 * 1024 * 1024)
    for index in range(3):
        _write_bytes(repo / f"part{index}.bin", 600 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, max_file_mb=1)
    text = summary_text(plan, "laptop", tmp_path / "target")

    ignored = _section(text, "ignored")
    oversized = _section(text, "oversized")
    trimmed = _section(text, "trimmed")
    assert ignored == [
        "directory\t-\t-\t-\t.git\tignored by defaults directory pattern '.git'",
        "directory\t-\t-\t-\tnode_modules\tignored by defaults directory pattern "
        "'node_modules'",
    ]
    assert [line.split("\t")[4] for line in oversized] == ["large.bin"]
    assert len(trimmed) == 2
    assert all(line.startswith("file\tuncommitted\t") for line in trimmed)
    assert "ignored_count=2" in text
    assert "oversized_count=1" in text
    assert "trimmed_count=2" in text


def test_private_sync_ignore_entries_are_ignored_with_rule_source(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".private-sync-ignore").write_text("cache/\nfile:*.log\n", encoding="utf-8")
    _write_bytes(repo / "cache" / "x", 512)
    _write_bytes(repo / "debug.log", 64)
    _write_bytes(repo / "keep.txt", 64)

    plan = build_sync_plan(repo)

    ignored = {item.path: item for item in plan.exclusions_in("ignored")}
    assert set(ignored) == {"cache", "debug.log"}
    assert ignored["cache"].path_type == "directory"
    assert ignored["cache"].pattern == "cache"
    assert ignored["debug.log"].path_type == "file"
    assert ignored["debug.log"].pattern == "*.log"
    for item in ignored.values():
        assert item.rule_source == ".private-sync-ignore"
        assert item.size_bytes is None

    payload = summary_data(plan, "laptop", tmp_path / "target")
    assert [entry["path"] for entry in payload["ignored"]] == ["cache", "debug.log"]
    assert all(
        entry["rule_source"] == ".private-sync-ignore"
        and entry["size_bytes"] is None
        and entry["human_size"] is None
        for entry in payload["ignored"]
    )
    assert payload["oversized"] == []
    assert payload["trimmed"] == []


def test_summary_text_always_includes_human_fields(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.txt", 128)

    plan = build_sync_plan(repo)
    text = summary_text(plan, "laptop", tmp_path / "target")

    assert "human_total_scanned=128B" in text
    assert "human_included=128B" in text


def test_summary_data_always_includes_human_fields(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a.txt", 128)

    plan = build_sync_plan(repo)
    data = summary_data(plan, "laptop", tmp_path / "target")

    assert data["totals"]["human_total_scanned"] == "128B"
    assert "human_max_total" in data["thresholds"]


def test_build_sync_plan_all_or_nothing_includes_everything_when_under_budget(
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
        bypass_size_exclusions=True,
    )

    assert plan.included_bytes == plan.total_scanned_bytes
    assert all(
        item.category == "ignored" and item.path_type == "directory"
        for item in plan.exclusions
    )
    assert not any(item.path in {"bigdir", "small.txt"} for item in plan.exclusions)
    assert plan.over_budget is False
    assert plan.largest_files == []
    assert plan.largest_directories == []
    assert plan.estimated_compressed_bytes is None


def test_build_sync_plan_all_or_nothing_still_honors_pattern_ignores(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "node_modules" / "pkg" / "index.js", 1024)
    _write_bytes(repo / "small.txt", 100)

    plan = build_sync_plan(repo, bypass_size_exclusions=True)

    assert any(
        item.category == "ignored"
        and item.path_type == "directory"
        and item.path == "node_modules"
        for item in plan.exclusions
    )
    assert plan.total_scanned_bytes == 100
    assert plan.included_bytes == 100


def test_build_sync_plan_all_or_nothing_marks_oversized_and_populates_largest(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "parent" / "leaf" / "a.bin", 6 * 1024 * 1024)
    _write_bytes(repo / "small.txt", 200)

    plan = build_sync_plan(repo, max_total_mb=1, bypass_size_exclusions=True)

    assert plan.over_budget is True
    assert plan.included_bytes == plan.total_scanned_bytes
    assert plan.largest_files
    assert plan.largest_files[0].path == "parent/leaf/a.bin"
    assert plan.largest_directories
    # "parent" holds nothing besides "leaf", so only "leaf" is listed.
    assert [item.path for item in plan.largest_directories] == ["parent/leaf"]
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


def test_oversized_report_ranks_non_leaf_directories(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    for index in range(3):
        _write_bytes(repo / "data" / f"part{index}" / "x.bin", 1024 * 1024)
    _write_bytes(repo / "media" / "clip.bin", 2 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, bypass_size_exclusions=True)

    assert [item.path for item in plan.largest_directories][:2] == ["data", "media"]
    assert "data\t" in oversized_report_text(plan)


def test_oversized_report_lists_a_deep_chain_once(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "a" / "b" / "c" / "d" / "big.bin", 3 * 1024 * 1024)
    _write_bytes(repo / "z" / "y" / "small.bin", 900 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, bypass_size_exclusions=True)

    assert [item.path for item in plan.largest_directories] == ["a/b/c/d", "z/y"]


def test_build_sync_plan_all_or_nothing_estimates_compressed_size_by_extension(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write_bytes(repo / "data.txt", 5 * 1024 * 1024)
    _write_bytes(repo / "archive.jar", 5 * 1024 * 1024)

    plan = build_sync_plan(repo, max_total_mb=1, bypass_size_exclusions=True)

    assert plan.over_budget is True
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


def test_root_git_does_not_count_when_the_ignore_file_omits_it(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write_bytes(repo / ".git" / "objects" / "pack", 3 * 1024 * 1024)
    _write_bytes(repo / "sub" / ".git" / "HEAD", 10)
    _write_bytes(repo / "notes.txt", 100)
    (repo / ".private-sync-ignore").write_text("cache/\n", encoding="utf-8")

    plan = build_sync_plan(repo, max_total_mb=1, bypass_size_exclusions=True)

    # rsync always excludes the root .git, but a nested one is only ignored by rule.
    assert not plan.over_budget
    assert plan.total_scanned_bytes == 100 + 10 + len("cache/\n")
    assert not any(item.path.startswith(".git") for item in plan.exclusions)
