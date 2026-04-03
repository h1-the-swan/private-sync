from pathlib import Path

from private_sync.planner import SyncPlan, Thresholds
from private_sync.syncer import build_rsync_command


def test_build_rsync_command_writes_excludes_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    (repo / ".git").mkdir(parents=True)

    plan = SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(
            max_total_bytes=1000,
            max_file_bytes=500,
            max_dir_bytes=700,
        ),
        total_scanned_bytes=0,
        included_bytes=0,
        exclusions=[],
    )

    command = build_rsync_command(plan, target)

    assert command.excludes_file == repo / ".private-sync" / "rsync-excludes.txt"
    assert command.excludes_file.exists()

    content = command.excludes_file.read_text(encoding="utf-8")
    assert ".git" in content
    assert ".private-sync" not in content
    assert "--protect-args" not in command.command
