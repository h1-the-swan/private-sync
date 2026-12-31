from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.built_in_ignores import ignored_directory, ignored_file
from private_sync.errors import DIRECTORY_IS_PROJECT, CodedError
from private_sync.paths import display_path


@dataclass
class Discovery:
    """What a search below a Repos Root found.

    `repos` are the paths of repositories, sorted. `unreadable` are directories that
    couldn't be searched, with the reason. `ignored` are directories that weren't,
    because of a built-in ignore. `outside` are files and directories without
    any repository, relative to the Repos Root. Directories in it end in "/".
    """

    repos: list[Path] = field(default_factory=list)
    unreadable: list[tuple[Path, str]] = field(default_factory=list)
    ignored: list[Path] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)


def is_repo(path: Path) -> bool:
    # A `.git` that is a symlink to nowhere is a repository that can't be used.
    return path.is_dir() and os.path.lexists(path / ".git")


def is_git_directory(path: Path) -> bool:
    """Whether this looks like a git directory, such as that of a bare repository."""
    return (
        (path / "HEAD").is_file()
        and (path / "objects").is_dir()
        and (path / "refs").is_dir()
    )


def dot_git_target(dot_git: Path) -> Path | None:
    """The git directory that a `.git` stands for, or None if there is none."""
    # Unlike Path.resolve, `realpath` accepts a loop of symlinks.
    if not dot_git.is_dir():
        try:
            content = os.fsdecode(dot_git.read_bytes())
        except OSError:
            return None
        if not content.startswith("gitdir: "):
            return None
        dot_git = dot_git.parent / content.removeprefix("gitdir: ").rstrip("\n")
    return Path(os.path.realpath(dot_git)) if dot_git.is_dir() else None


def discover_repos(source: Path) -> Discovery:
    """Find git repositories under a Repos Root, stopping at the first `.git`.

    A directory containing `.git` is not searched further, because repositories nested
    inside it belong to its Project. Neither is a bare repository. Directories with a
    built-in ignore are not searched either, which skips vendored repositories under
    `node_modules` and the like. A child is checked for `.git` before the built-in
    ignores are applied, so a repository named e.g. `build` is still found.

    Raises CodedError if `source` is a repository.
    """
    if is_repo(source) or is_git_directory(source):
        raise CodedError(
            f"{display_path(str(source))} is itself a git repository. Run without "
            "--multi-project to use it as one Project",
            DIRECTORY_IS_PROJECT,
        )
    return search_below(source)


def search_below(source: Path) -> Discovery:
    """Like `discover_repos`, but without looking at `source` itself."""
    found = Discovery()

    def add_unreadable(error: OSError) -> None:
        found.unreadable.append((Path(error.filename), error.strerror or str(error)))

    repos: list[Path] = []
    with_files: set[Path] = set()
    for dirpath, dirnames, filenames in os.walk(source, onerror=add_unreadable):
        directory = Path(dirpath)
        descend: list[str] = []
        for name in dirnames:
            child = directory / name
            try:
                if is_repo(child) or is_git_directory(child):
                    repos.append(child)
                elif ignored_directory(str(child)) is None:
                    descend.append(name)
                else:
                    found.ignored.append(child)
            except OSError as exc:
                found.unreadable.append((child, exc.strerror or str(exc)))
        dirnames[:] = descend
        if not all(map(ignored_file, filenames)):
            with_files |= _with_parents(directory)

    # A symlink to a repository would otherwise list it twice.
    unique: dict[Path, Path] = {}
    for repo in sorted(repos):
        unique.setdefault(repo.resolve(), repo)
    found.repos = sorted(unique.values())
    found.unreadable.sort()
    found.ignored.sort()
    found.outside = sorted(_outside(source, set(repos), with_files))
    return found


def _with_parents(path: Path) -> set[Path]:
    return {path, *path.parents}


def _outside(source: Path, repos: set[Path], with_files: set[Path]) -> Iterator[str]:
    """The files beside repositories, and the topmost directories without one."""
    on_the_way = {source}.union(*(repo.parents for repo in repos))
    for directory in on_the_way:
        if not directory.is_relative_to(source):
            continue
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue  # It was there a moment ago.
        for entry in entries:
            path = Path(entry.path)
            name = str(path.relative_to(source))
            if path in repos or path in on_the_way:
                continue
            if entry.is_dir(follow_symlinks=False):
                if path in with_files:
                    yield f"{name}/"
            elif ignored_file(entry.name) is None:
                yield name
