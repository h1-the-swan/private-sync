from __future__ import annotations

import os
import subprocess
from pathlib import Path

# Set when running inside a git hook or `git rebase -x`, and would override `-C`.
_GIT_REPO_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


class GitError(Exception):
    """git couldn't be run, or failed."""


def run_git(repo_path: Path, *args: str) -> str:
    """Run git in a repository without changing it, and return what it printed."""
    # --no-optional-locks keeps `git status` from refreshing the index.
    command = ["git", "--no-optional-locks", "-C", str(repo_path), *args]
    env = {key: value for key, value in os.environ.items() if key not in _GIT_REPO_ENV}
    try:
        proc = subprocess.run(command, capture_output=True, check=False, env=env)
    except OSError as exc:
        raise GitError(f"could not run git: {exc}") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode(errors="replace").strip()
        raise GitError(f"`git {' '.join(args)}` failed: {stderr}")
    return proc.stdout.decode(errors="surrogateescape")


def git_status(repo_path: Path) -> dict[str, str]:
    """Map each path `git status` reports to its two-letter status code.

    Paths are relative to the repository, with "/" separators. One ending in "/" stands
    for a whole directory that git reports as one entry: an ignored directory or a
    nested repository. A submodule is also one entry, but has no trailing "/".
    """
    output = run_git(
        repo_path,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignored=matching",
    )
    fields = iter(output.split("\0"))
    statuses: dict[str, str] = {}
    for entry in fields:
        if not entry:
            continue
        status, path = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            # A rename or copy is followed by its source path, which is gone from the
            # working tree (rename) or unchanged (copy).
            next(fields)
        statuses[path] = status
    return statuses
