from __future__ import annotations

import logging
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from private_sync.planner import METADATA_DIR_NAME, Exclusion, SyncPlan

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
        exclusion.path_type == "directory"
        and not (repo_path / exclusion.path).is_symlink()
    ):
        pattern += "/"
    return pattern


def build_rsync_command(
    plan: SyncPlan,
    repo_folder: Path,
    human_readable: bool = False,
    print_only: bool = False,
) -> SyncCommand:
    """Prepare the rsync run that mirrors a Repo into its Repo Folder.

    The Repo Folder is a strict mirror: `--delete-excluded` removes anything that has
    become an Exclusion since the last run, and the protect rule keeps the Repo
    Folder's own `.private-sync/` from being deleted. openrsync ignores that rule, so
    `run_sync` also restores the directory. The excludes file is written into
    that directory, or, with `print_only`, into a temporary file so nothing on the
    Target changes.
    """
    rsync_path = shutil.which("rsync")
    if not rsync_path:
        raise RuntimeError("rsync is not installed or not available on PATH")

    # "/.git" with no trailing slash also covers a worktree or submodule's .git file.
    # A source Repo may still hold a .private-sync/ from before the Summary moved to
    # the Target; it must never be synced over the Repo Folder's own.
    patterns = ["/.git", f"/{METADATA_DIR_NAME}"]
    seen = {".git", METADATA_DIR_NAME}
    for exclusion in plan.exclusions:
        if exclusion.path in seen:
            continue
        seen.add(exclusion.path)
        patterns.append(exclude_pattern(exclusion, plan.repo_path))
    content = "".join(f"{pattern}\n" for pattern in patterns)

    if print_only:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            prefix="private-sync-excludes-",
            suffix=".txt",
            delete=False,
        ) as file_handle:
            file_handle.write(content)
        excludes_file = Path(file_handle.name)
    else:
        metadata_dir = repo_folder / METADATA_DIR_NAME
        metadata_dir.mkdir(parents=True, exist_ok=True)
        excludes_file = metadata_dir / "rsync-excludes.txt"
        excludes_file.write_text(content, encoding="utf-8")

    source = f"{plan.repo_path.as_posix().rstrip('/')}/"
    destination = f"{repo_folder.as_posix().rstrip('/')}/"

    command = [
        rsync_path,
        "-a",
        "--delete",
        "--delete-excluded",
        "--stats",
        f"--filter=P /{METADATA_DIR_NAME}/",
        f"--exclude-from={excludes_file}",
        source,
        destination,
    ]
    if human_readable:
        command.insert(4, "--human-readable")

    logger.debug(f"Prepared rsync command for {plan.repo_path}")

    return SyncCommand(command=command, excludes_file=excludes_file)


def _restore_metadata(metadata_dir: Path, saved: dict[Path, bytes]) -> None:
    # A missing Repo Folder means the Target itself went away, such as an unplugged
    # disk, so don't recreate the path.
    if not metadata_dir.parent.is_dir():
        return
    for path, content in saved.items():
        if not path.exists():
            metadata_dir.mkdir(exist_ok=True)
            path.write_bytes(content)


def run_sync(command: SyncCommand, print_only: bool = False) -> int:
    rendered = shlex.join(command.command)
    print(f"{rendered}")
    logger.info(f"rsync command: {rendered}")

    if print_only:
        logger.info("Print-only mode enabled; skipping rsync execution")
        return 0

    # openrsync, the rsync on newer macOS, ignores filter rules when deleting with
    # --delete-excluded, so it deletes .private-sync/ despite the protect rule.
    metadata_dir = command.excludes_file.parent
    saved = {
        path: path.read_bytes() for path in metadata_dir.iterdir() if path.is_file()
    }
    try:
        proc = subprocess.run(command.command, check=False)
    finally:
        _restore_metadata(metadata_dir, saved)
    logger.info(f"rsync exited with code {proc.returncode}")
    return proc.returncode
