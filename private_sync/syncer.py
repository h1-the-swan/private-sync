from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from private_sync.planner import SyncPlan

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncCommand:
    command: list[str]
    excludes_file: Path


def build_rsync_command(
    plan: SyncPlan,
    target_root: Path,
    human_readable: bool = False,
    metadata_dir_name: str = ".private-sync",
    excludes_filename: str = "rsync-excludes.txt",
    source_root: Path | None = None,
) -> SyncCommand:
    rsync_path = shutil.which("rsync")
    if not rsync_path:
        raise RuntimeError("rsync is not installed or not available on PATH")

    # Preserve directory structure if source_root is provided
    if source_root:
        rel_path = plan.repo_path.relative_to(source_root)
        target_repo = target_root / rel_path
    else:
        target_repo = target_root / plan.repo_path.name
    target_repo.mkdir(parents=True, exist_ok=True)

    metadata_dir = plan.repo_path / metadata_dir_name
    metadata_dir.mkdir(parents=True, exist_ok=True)
    excludes_file = metadata_dir / excludes_filename
    with excludes_file.open("w", encoding="utf-8") as file_handle:
        # Write .git only if not already in exclusions
        if ".git" not in plan.excluded_paths:
            file_handle.write(".git\n")
        for excluded in plan.excluded_paths:
            file_handle.write(f"{excluded}\n")

    source = f"{plan.repo_path.as_posix().rstrip('/')}/"
    destination = f"{target_repo.as_posix().rstrip('/')}/"

    command = [
        rsync_path,
        "-a",
        "--delete",
        "--stats",
        f"--exclude-from={excludes_file}",
        source,
        destination,
    ]
    if human_readable:
        command.insert(3, "--human-readable")

    logger.debug("Prepared rsync command for %s", plan.repo_path)

    return SyncCommand(command=command, excludes_file=excludes_file)


def run_sync(command: SyncCommand, print_only: bool = False) -> int:
    rendered = " ".join(subprocess.list2cmdline([part]) for part in command.command)
    print(f"{rendered}")
    logger.info(f"rsync command: {rendered}")

    if print_only:
        logger.info("Print-only mode enabled; skipping rsync execution")
        return 0

    proc = subprocess.run(command.command, check=False)
    logger.info(f"rsync exited with code {proc.returncode}")
    return proc.returncode
