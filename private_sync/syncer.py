from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from private_sync.planner import Exclusion, SyncPlan

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncCommand:
    command: list[str]
    excludes_file: Path


_WILDCARD_CHARS = "*?["


def exclude_pattern(exclusion: Exclusion, repo_path: Path) -> str:
    """Render an Exclusion as an rsync pattern matching only that path.

    The leading "/" anchors the pattern at the Repo root, and a trailing "/" limits a
    directory Exclusion to directories. A symlink to a directory gets no trailing "/",
    because rsync -a sends it as a symlink, which a "dir/" pattern doesn't match. rsync
    only treats a backslash as an escape when the pattern contains a wildcard
    character, so escaping is applied only then; a path with a backslash but no
    wildcard already matches literally.
    """
    path = exclusion.path
    if any(char in path for char in _WILDCARD_CHARS):
        path = "".join(f"\\{char}" if char in "\\*?[" else char for char in path)
    pattern = f"/{path}"
    if (
        exclusion.kind.endswith("directory")
        and not (repo_path / exclusion.path).is_symlink()
    ):
        pattern += "/"
    return pattern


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
    # "/.git" with no trailing slash also covers a worktree or submodule's .git file.
    patterns = ["/.git"]
    seen = {".git"}
    for exclusion in plan.exclusions:
        if exclusion.path in seen:
            continue
        seen.add(exclusion.path)
        patterns.append(exclude_pattern(exclusion, plan.repo_path))
    with excludes_file.open("w", encoding="utf-8") as file_handle:
        for pattern in patterns:
            file_handle.write(f"{pattern}\n")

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

    logger.debug(f"Prepared rsync command for {plan.repo_path}")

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
