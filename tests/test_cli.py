from pathlib import Path

import pytest

from private_sync import cli
from private_sync.planner import SyncPlan, Thresholds
from private_sync.syncer import SyncCommand


def test_resolve_repos_single_mode(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    repos = cli._resolve_repos(repo, multi_repo=False)

    assert repos == [repo]


def test_resolve_repos_single_mode_without_git(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)

    repos = cli._resolve_repos(repo, multi_repo=False)

    assert repos == [repo]


def test_resolve_repos_multi_mode(tmp_path: Path) -> None:
    root = tmp_path / "root"
    repo1 = root / "repo1"
    repo2 = root / "repo2"
    (repo1 / ".git").mkdir(parents=True)
    (repo2 / ".git").mkdir(parents=True)

    repos = cli._resolve_repos(root, multi_repo=True)

    assert repos == [repo1, repo2]


def test_main_print_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    (repo / ".git").mkdir(parents=True)
    (repo / "a.txt").write_text("hello", encoding="utf-8")

    plan = SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(
            max_total_bytes=1000, max_file_bytes=1000, max_dir_bytes=1000
        ),
        total_scanned_bytes=5,
        included_bytes=5,
        exclusions=[],
    )

    monkeypatch.setattr(cli, "build_sync_plan", lambda **_: plan)
    monkeypatch.setattr(
        cli,
        "write_summary",
        lambda _plan, human_readable: repo / ".private-sync" / "summary.txt",
    )
    monkeypatch.setattr(
        cli,
        "build_rsync_command",
        lambda _plan, _target, human_readable, **kwargs: SyncCommand(
            command=["rsync", "src", "dst"], excludes_file=tmp_path / "exclude.txt"
        ),
    )
    monkeypatch.setattr(
        cli, "run_sync", lambda _command, print_only: 0 if print_only else 1
    )

    exit_code = cli.main([str(repo), str(target), "--print-rsync-command"])

    assert exit_code == 0


def test_main_writes_json_summary_when_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    (repo / ".git").mkdir(parents=True)
    (repo / "a.txt").write_text("hello", encoding="utf-8")

    plan = SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(
            max_total_bytes=1000, max_file_bytes=1000, max_dir_bytes=1000
        ),
        total_scanned_bytes=5,
        included_bytes=5,
        exclusions=[],
    )

    called = {"json": False}

    monkeypatch.setattr(cli, "build_sync_plan", lambda **_: plan)
    monkeypatch.setattr(
        cli,
        "write_summary",
        lambda _plan, human_readable: repo / ".private-sync" / "summary.txt",
    )

    def _fake_write_summary_json(_plan, human_readable):
        called["json"] = True
        return repo / ".private-sync" / "summary.json"

    monkeypatch.setattr(cli, "write_summary_json", _fake_write_summary_json)
    monkeypatch.setattr(
        cli,
        "build_rsync_command",
        lambda _plan, _target, human_readable, **kwargs: SyncCommand(
            command=["rsync", "src", "dst"], excludes_file=tmp_path / "exclude.txt"
        ),
    )
    monkeypatch.setattr(cli, "run_sync", lambda _command, print_only: 0)

    exit_code = cli.main(
        [
            str(repo),
            str(target),
            "--print-rsync-command",
            "--summary-json",
        ]
    )

    assert exit_code == 0
    assert called["json"] is True


def test_main_aborts_when_bypass_and_oversized(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    (repo / ".git").mkdir(parents=True)

    plan = SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(
            max_total_bytes=1000, max_file_bytes=1000, max_dir_bytes=1000
        ),
        total_scanned_bytes=5000,
        included_bytes=5000,
        exclusions=[],
    )

    called = {"write_summary": False, "build_rsync_command": False, "run_sync": False}

    monkeypatch.setattr(cli, "build_sync_plan", lambda **_: plan)

    def _fail_if_called(name):
        def _inner(*_args, **_kwargs):
            called[name] = True

        return _inner

    monkeypatch.setattr(cli, "write_summary", _fail_if_called("write_summary"))
    monkeypatch.setattr(
        cli, "build_rsync_command", _fail_if_called("build_rsync_command")
    )
    monkeypatch.setattr(cli, "run_sync", _fail_if_called("run_sync"))

    exit_code = cli.main([str(repo), str(target), "--no-size-exclusions"])

    assert exit_code == 1
    assert called == {
        "write_summary": False,
        "build_rsync_command": False,
        "run_sync": False,
    }


def test_main_multi_repo_aborts_on_first_oversized_repo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    repo1 = root / "repo1"
    repo2 = root / "repo2"
    (repo1 / ".git").mkdir(parents=True)
    (repo2 / ".git").mkdir(parents=True)
    target = tmp_path / "target"

    oversized_plan = SyncPlan(
        repo_path=repo1,
        thresholds=Thresholds(
            max_total_bytes=1000, max_file_bytes=1000, max_dir_bytes=1000
        ),
        total_scanned_bytes=5000,
        included_bytes=5000,
        exclusions=[],
    )
    normal_plan = SyncPlan(
        repo_path=repo2,
        thresholds=Thresholds(
            max_total_bytes=1000, max_file_bytes=1000, max_dir_bytes=1000
        ),
        total_scanned_bytes=5,
        included_bytes=5,
        exclusions=[],
    )

    def _fake_build_sync_plan(*, repo_path, **_kwargs):
        return oversized_plan if repo_path == repo1 else normal_plan

    processed: list[Path] = []

    monkeypatch.setattr(cli, "build_sync_plan", _fake_build_sync_plan)
    monkeypatch.setattr(
        cli,
        "write_summary",
        lambda _plan, human_readable: processed.append(_plan.repo_path),
    )
    monkeypatch.setattr(
        cli,
        "build_rsync_command",
        lambda _plan, _target, human_readable, **kwargs: SyncCommand(
            command=["rsync", "src", "dst"], excludes_file=tmp_path / "exclude.txt"
        ),
    )
    monkeypatch.setattr(cli, "run_sync", lambda _command, print_only: 0)

    exit_code = cli.main(
        [str(root), str(target), "--multi-repo", "--no-size-exclusions"]
    )

    assert exit_code == 1
    assert processed == []


def test_main_bypass_fits_under_budget_proceeds_normally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    (repo / ".git").mkdir(parents=True)

    plan = SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(
            max_total_bytes=1000, max_file_bytes=1000, max_dir_bytes=1000
        ),
        total_scanned_bytes=5,
        included_bytes=5,
        exclusions=[],
    )

    called = {"write_summary": False, "build_rsync_command": False, "run_sync": False}

    monkeypatch.setattr(cli, "build_sync_plan", lambda **_: plan)

    def _mark_called(name, return_value=None):
        def _inner(*_args, **_kwargs):
            called[name] = True
            return return_value

        return _inner

    monkeypatch.setattr(
        cli, "write_summary", _mark_called("write_summary", repo / "summary.txt")
    )
    monkeypatch.setattr(
        cli,
        "build_rsync_command",
        _mark_called(
            "build_rsync_command",
            SyncCommand(
                command=["rsync", "src", "dst"], excludes_file=tmp_path / "exclude.txt"
            ),
        ),
    )
    monkeypatch.setattr(cli, "run_sync", _mark_called("run_sync", 0))

    exit_code = cli.main([str(repo), str(target), "--no-size-exclusions"])

    assert exit_code == 0
    assert called == {
        "write_summary": True,
        "build_rsync_command": True,
        "run_sync": True,
    }


def test_init_ignore_creates_template(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    exit_code = cli.main([str(repo), "--init-ignore"])

    assert exit_code == 0
    ignore_file = repo / ".private-sync-ignore"
    assert ignore_file.exists()
    content = ignore_file.read_text(encoding="utf-8")
    assert "dir:.venv*" in content
    assert ".private-sync" not in content
