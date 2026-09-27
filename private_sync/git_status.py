from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# Set when running inside a git hook or `git rebase -x`, and would override `-C`.
_GIT_REPO_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


@dataclass(frozen=True)
class UncommittedContent:
    """Which paths in a Repo are Uncommitted Content.

    `paths` holds Repo-relative POSIX paths. An entry ending in "/" stands for a whole
    directory that git reported as one entry (an ignored directory, a nested
    repository or a submodule). When `everything` is set, every path counts.
    """

    everything: bool
    paths: frozenset[str] = frozenset()
    warning: str | None = None

    def contains(self, rel_path: str) -> bool:
        if self.everything or rel_path in self.paths:
            return True
        parts = rel_path.split("/")
        return any(
            "/".join(parts[:depth]) + "/" in self.paths
            for depth in range(1, len(parts))
        )


class _GitError(Exception):
    pass


def _git(repo_path: Path, *args: str) -> str:
    # --no-optional-locks keeps `git status` from refreshing the index in the Repo.
    command = ["git", "--no-optional-locks", "-C", str(repo_path), *args]
    env = {key: value for key, value in os.environ.items() if key not in _GIT_REPO_ENV}
    try:
        proc = subprocess.run(command, capture_output=True, check=False, env=env)
    except OSError as exc:
        raise _GitError(f"could not run git: {exc}") from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode(errors="replace").strip()
        raise _GitError(f"`git {' '.join(args)}` failed: {stderr}")
    return proc.stdout.decode(errors="surrogateescape")


def _ok(repo_path: Path, *args: str) -> bool:
    try:
        _git(repo_path, *args)
    except _GitError:
        return False
    return True


def _status_paths(repo_path: Path) -> set[str]:
    output = _git(
        repo_path,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignored=matching",
    )
    fields = output.split("\0")
    paths: set[str] = set()
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if not entry:
            continue
        status, path = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            # A rename or copy is followed by its source path, which is gone from the
            # working tree (rename) or unchanged (copy).
            index += 1
        paths.add(path)
    return paths


def _unpushed_paths(repo_path: Path) -> set[str]:
    if not _ok(repo_path, "rev-parse", "--verify", "--quiet", "HEAD"):
        return set()  # No commits yet, so everything is untracked.
    if _ok(repo_path, "rev-parse", "--verify", "--quiet", "@{upstream}"):
        output = _git(repo_path, "diff", "--name-only", "-z", "@{upstream}...HEAD")
    else:
        # Without an upstream (including a detached HEAD) every commit is unpushed.
        output = _git(repo_path, "log", "--name-only", "--format=", "-z", "HEAD")
    return {path for path in output.split("\0") if path}


def find_uncommitted_content(repo_path: Path) -> UncommittedContent:
    """Ask git which files in a Repo exist only on this machine.

    A Repo that is not a git repository is all Uncommitted Content. So is one where
    git fails, and the result then carries a warning for the Summary.
    """
    if not (repo_path / ".git").exists():
        return UncommittedContent(everything=True)
    try:
        paths = _status_paths(repo_path) | _unpushed_paths(repo_path)
    except _GitError as exc:
        warning = f"{exc}; treating all content as Uncommitted Content"
        logger.warning(f"{repo_path}: {warning}")
        return UncommittedContent(everything=True, warning=warning)
    # git reports a submodule as one path with no trailing "/", both in its status and
    # in the commits that move it. Make it cover the files inside.
    normalized = {
        path + "/" if not path.endswith("/") and (repo_path / path).is_dir() else path
        for path in paths
    }
    return UncommittedContent(everything=False, paths=frozenset(normalized))
