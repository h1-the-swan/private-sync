import shutil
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
        thresholds=Thresholds(max_total_bytes=1000, max_file_bytes=1000),
        total_scanned_bytes=5,
        included_bytes=5,
        exclusions=[],
    )

    monkeypatch.setattr(cli, "build_sync_plan", lambda **_: plan)
    monkeypatch.setattr(
        cli,
        "write_summary",
        lambda _plan, *_: target / ".private-sync" / "summary.txt",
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
        thresholds=Thresholds(max_total_bytes=1000, max_file_bytes=1000),
        total_scanned_bytes=5,
        included_bytes=5,
        exclusions=[],
    )

    called = {"json": False}

    monkeypatch.setattr(cli, "build_sync_plan", lambda **_: plan)
    monkeypatch.setattr(
        cli,
        "write_summary",
        lambda _plan, *_: target / ".private-sync" / "summary.txt",
    )

    def _fake_write_summary_json(_plan, *_):
        called["json"] = True
        return target / ".private-sync" / "summary.json"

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
            "--summary-json",
        ]
    )

    assert exit_code == 0
    assert called["json"] is True


def test_main_skips_over_budget_repo_in_all_or_nothing_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    (repo / ".git").mkdir(parents=True)

    plan = SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(max_total_bytes=1000, max_file_bytes=1000),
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


def test_main_multi_repo_skips_over_budget_repo_and_continues(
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
        thresholds=Thresholds(max_total_bytes=1000, max_file_bytes=1000),
        total_scanned_bytes=5000,
        included_bytes=5000,
        exclusions=[],
    )
    normal_plan = SyncPlan(
        repo_path=repo2,
        thresholds=Thresholds(max_total_bytes=1000, max_file_bytes=1000),
        total_scanned_bytes=5,
        included_bytes=5,
        exclusions=[],
    )

    def _fake_build_sync_plan(*, repo_path, **_kwargs):
        return oversized_plan if repo_path == repo1 else normal_plan

    summarised: list[Path] = []
    synced: list[str] = []

    monkeypatch.setattr(cli, "build_sync_plan", _fake_build_sync_plan)
    monkeypatch.setattr(
        cli,
        "write_summary",
        lambda _plan, *_: summarised.append(_plan.repo_path),
    )
    monkeypatch.setattr(
        cli,
        "build_rsync_command",
        lambda _plan, _target, human_readable, **kwargs: SyncCommand(
            command=["rsync", str(_plan.repo_path)],
            excludes_file=tmp_path / "exclude.txt",
        ),
    )

    def _fake_run_sync(command: SyncCommand, print_only: bool) -> int:
        synced.append(command.command[1])
        return rsync_code

    monkeypatch.setattr(cli, "run_sync", _fake_run_sync)

    rsync_code = 0
    exit_code = cli.main(
        [str(root), str(target), "--multi-repo", "--no-size-exclusions"]
    )

    assert exit_code == 1
    assert summarised == [repo2]
    assert synced == [str(repo2)]

    # An rsync failure code is more specific than "a Repo was skipped".
    summarised.clear()
    synced.clear()
    rsync_code = 23
    exit_code = cli.main(
        [str(root), str(target), "--multi-repo", "--no-size-exclusions"]
    )

    assert exit_code == 23
    assert summarised == [repo2]
    assert synced == [str(repo2)]


def test_main_all_or_nothing_fits_under_budget_proceeds_normally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    (repo / ".git").mkdir(parents=True)

    plan = SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(max_total_bytes=1000, max_file_bytes=1000),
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


@pytest.mark.parametrize("option", ["--max-total-mb", "--max-file-mb"])
@pytest.mark.parametrize("value", ["-1", "nan"])
def test_size_options_reject_negative_values(option: str, value: str) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["src", "dst", option, value])


needs_rsync = pytest.mark.skipif(shutil.which("rsync") is None, reason="needs rsync")


@pytest.fixture
def mirror_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    repo = home / "code" / "repo"
    repo.mkdir(parents=True)
    (repo / "big.txt").write_bytes(b"x" * 1000)
    (repo / "small.txt").write_bytes(b"x" * 100)
    monkeypatch.setenv("HOME", str(home))
    target = tmp_path / "target"
    return repo, target, target / "m" / "code" / "repo"


def _mirror(repo: Path, target: Path, *extra: str) -> int:
    return cli.main([str(repo), str(target), "--machine", "m", *extra])


def _files(folder: Path) -> set[str]:
    return {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file()
    }


@needs_rsync
def test_newly_trimmed_file_is_removed_from_the_target(mirror_setup) -> None:
    repo, target, folder = mirror_setup

    assert _mirror(repo, target, "--summary-json") == 0
    assert {"big.txt", "small.txt"} <= _files(folder)

    # 0.0005MB is 524 bytes: big.txt no longer fits and is Trimmed.
    assert _mirror(repo, target, "--max-total-mb", "0.0005") == 0

    # summary.json from run 1 would describe run 1, so it is removed.
    assert _files(folder) == {
        "small.txt",
        ".private-sync/summary.txt",
        ".private-sync/rsync-excludes.txt",
    }
    summary = (folder / ".private-sync" / "summary.txt").read_text(encoding="utf-8")
    assert "trimmed_count=1" in summary
    assert "machine=m" in summary
    assert f"repo_folder={folder}" in summary
    excludes = (folder / ".private-sync" / "rsync-excludes.txt").read_text(
        encoding="utf-8"
    )
    assert "/big.txt" in excludes.splitlines()
    assert not (repo / ".private-sync").exists()


@needs_rsync
def test_stale_source_metadata_is_not_synced(mirror_setup) -> None:
    repo, target, folder = mirror_setup
    (repo / ".private-sync").mkdir()
    (repo / ".private-sync" / "summary.txt").write_text("stale", encoding="utf-8")
    (repo / ".private-sync" / "old.txt").write_text("stale", encoding="utf-8")

    assert _mirror(repo, target) == 0

    assert not (folder / ".private-sync" / "old.txt").exists()
    summary = (folder / ".private-sync" / "summary.txt").read_text(encoding="utf-8")
    assert summary.startswith("private-sync summary")
    assert "total_scanned_bytes=1100" in summary


@needs_rsync
def test_print_rsync_command_leaves_the_target_untouched(
    mirror_setup, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, target, folder = mirror_setup

    assert _mirror(repo, target, "--print-rsync-command") == 0

    assert not target.exists()
    assert not (repo / ".private-sync").exists()
    out = capsys.readouterr().out
    excludes = Path(out.split("temporary file ")[1].split(";")[0])
    assert excludes.read_text(encoding="utf-8").startswith("/.git\n")
    excludes.unlink()
    assert f"mkdir -p {folder}\n" in out

    assert _mirror(repo, target) == 0
    before = {path: path.stat().st_mtime_ns for path in folder.rglob("*")}

    assert _mirror(repo, target, "--print-rsync-command", "--max-total-mb", "0") == 0

    assert {path: path.stat().st_mtime_ns for path in folder.rglob("*")} == before
    out = capsys.readouterr().out
    Path(out.split("temporary file ")[1].split(";")[0]).unlink()


@needs_rsync
@pytest.mark.parametrize("rsync_exit", [0, 23])
def test_metadata_survives_an_rsync_that_ignores_the_protect_rule(
    mirror_setup,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rsync_exit: int,
) -> None:
    # openrsync skips filter rules when deleting with --delete-excluded, so dropping
    # the option from a real rsync run has the same effect.
    repo, target, folder = mirror_setup
    fake = tmp_path / "bin" / "rsync"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/sh\n"
        "for arg do\n"
        "  shift\n"
        '  case "$arg" in --filter=*) ;; *) set -- "$@" "$arg" ;; esac\n'
        "done\n"
        f'"{shutil.which("rsync")}" "$@"\n'
        f"exit {rsync_exit}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent), prepend=":")

    assert _mirror(repo, target, "--summary-json") == rsync_exit
    metadata = {
        ".private-sync/summary.txt",
        ".private-sync/summary.json",
        ".private-sync/rsync-excludes.txt",
    }
    assert _files(folder) == {"big.txt", "small.txt"} | metadata

    assert _mirror(repo, target, "--max-total-mb", "0.0005") == rsync_exit
    assert _files(folder) == {"small.txt"} | metadata - {".private-sync/summary.json"}
    summary = (folder / ".private-sync" / "summary.txt").read_text(encoding="utf-8")
    assert "trimmed_count=1" in summary
