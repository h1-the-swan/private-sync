import json
from pathlib import Path

from private_sync.planner import (
    build_sync_plan,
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
    summary_json_path = write_summary_json(plan, human_readable=True)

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
