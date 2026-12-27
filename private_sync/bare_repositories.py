"""Find restored directories that git takes for repositories although they aren't.

git uses a directory with `HEAD`, `objects` and `refs` as a repository, whatever its
name is. If someone runs git there, even only through their shell prompt, the config in
it can name programs. The files of a Project can look like that, by accident or because
the Archive was made to do harm.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Iterable, Iterator
from pathlib import Path

from private_sync.git_settings import has_only_harmless, read_settings
from private_sync.git_status import GitError
from private_sync.paths import name_some
from private_sync.saved_state import CONFIG, HOOKS, WORKTREE_CONFIG

HEAD = "HEAD"
# A restored `HEAD` has this name where git must not find a repository.
NOT_HEAD = "HEAD-not-in-effect"

# Other files that lead git elsewhere, or that name remotes in an old way.
_LEADS_ELSEWHERE = ("commondir", WORKTREE_CONFIG)
_OLD_REMOTES = ("remotes", "branches")


def disarm_repositories(
    roots: Iterable[Path], git_directories: Collection[Path]
) -> list[str]:
    """Look through restored files, and return what a user has to know as problems.

    A repository among the files that could make git run a program loses its `HEAD` to
    another name. `git_directories` are those that private-sync has made, which stay.
    """
    kept, disarmed = [], []
    for directory in sorted(set(_find(roots, git_directories))):
        if _is_harmless(directory):
            kept.append(str(directory))
        else:
            os.replace(directory / HEAD, directory / NOT_HEAD)
            disarmed.append(str(directory))
    problems = []
    if disarmed:
        problems.append(
            "git would take directories among the files for repositories, and could "
            f"run programs that they name. So {HEAD} is called {NOT_HEAD} there. Give "
            f"it back its name if you trust {CONFIG} and {HOOKS}/ beside it: "
            + name_some(disarmed)
        )
    if kept:
        problems.append(
            "git takes directories among the files for repositories, and uses the "
            "settings in them if you run it there. They look harmless, and nothing in "
            "them was changed: " + name_some(kept)
        )
    return problems


def _find(roots: Iterable[Path], git_directories: Collection[Path]) -> Iterator[Path]:
    made_here = {str(path) for path in git_directories}
    for root in roots:
        for dirpath, dirnames, _ in os.walk(root):
            if dirpath in made_here:
                dirnames.clear()
                continue
            has_git_directory = os.path.lexists(os.path.join(dirpath, ".git"))
            if has_git_directory and ".git" in dirnames:
                dirnames.remove(".git")
            if not has_git_directory and _is_repository(dirpath):
                yield Path(dirpath)


def _is_repository(directory: str) -> bool:
    """Whether git could use a directory as it is. See `is_git_directory` in git."""

    def has(name: str) -> bool:
        return os.path.lexists(os.path.join(directory, name))

    return has(HEAD) and (has("commondir") or (has("objects") and has("refs")))


def _is_harmless(directory: Path) -> bool:
    if any(os.path.lexists(directory / name) for name in _LEADS_ELSEWHERE):
        return False
    if any(_names_in(directory / name) for name in _OLD_REMOTES):
        return False
    if not all(name.endswith(".sample") for name in _names_in(directory / HOOKS)):
        return False
    config = directory / CONFIG
    if not os.path.lexists(config):
        return True
    if config.is_symlink() or not config.is_file():
        return False
    try:
        return has_only_harmless(read_settings(config, isolated=True))
    except GitError:
        return False


def _names_in(directory: Path) -> list[str]:
    try:
        return os.listdir(directory)
    except (FileNotFoundError, NotADirectoryError):
        return []
