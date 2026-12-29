"""Repoint the symlinks of a restored Project, and find those that lead out of it."""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from private_sync.archive import SavedFile
from private_sync.git_status import run_git
from private_sync.manifest_reader import Manifest


@dataclass
class RestoredLinks:
    """Symlinks that a user should know of, with where they lead, by new path.

    `outside` led out of the Project. `committed` are part of the git history and lead
    to where the Project was. `broken` are relative and led to a Checkout that has moved
    relative to theirs. All of these were left as they are, while `repointed` counts the
    absolute ones that now lead to the restored copy.
    """

    repointed: int = 0
    outside: dict[Path, str] = field(default_factory=dict)
    committed: dict[Path, str] = field(default_factory=dict)
    broken: dict[Path, str] = field(default_factory=dict)


def restore_links(
    manifest: Manifest,
    places: Mapping[str, Path],
    moves: Mapping[str, Path],
    links: RestoredLinks,
    *,
    has_index: bool,
) -> None:
    """Repoint absolute symlinks into the Project, and add to `links` what it found.
    Symlinks are never followed.

    `places` maps the directory of each restored Checkout in the Archive to its new
    path, and `moves` old directories of the Project to new ones. Without an index, no
    file comes from the git history. Raises GitError and OSError.
    """
    for checkout in manifest.checkouts:
        place, old_root = places.get(checkout.directory), checkout.path
        if place is None or old_root is None:
            continue
        saved = manifest.files_of(checkout)
        known: set[Path] = set()
        for path, is_committed in _symlinks(saved, place, has_index):
            new = place / path
            if leads_through_symlink(place, new, known):
                if is_committed:
                    continue  # Something else is there now.
                raise OSError(f"{new} is behind a symlink")
            target = os.readlink(new)
            old_directory = os.path.dirname(os.path.join(old_root, path))
            led_to = os.path.normpath(os.path.join(old_directory, target))
            now = moved(led_to, moves)
            if now is None:
                links.outside[new] = target
            elif not os.path.isabs(target):
                leads_to = os.path.normpath(os.path.join(new.parent, target))
                if leads_to != now:
                    links.broken[new] = target
            elif is_committed:
                links.committed[new] = target
            else:
                _repoint(new, now + "/" * target.endswith("/"))
                links.repointed += 1


def _symlinks(
    files: Mapping[str, SavedFile], place: Path, has_index: bool
) -> Iterator[tuple[str, bool]]:
    """The paths of the symlinks in a Checkout, and whether git has them like this."""
    for path, saved in files.items():
        if saved.target is not None:
            yield path, False
    if not has_index:
        return
    entries = run_git(place, "ls-files", "--stage", "-z", isolated=True).split("\0")
    for entry in filter(None, entries):
        details, _, path = entry.partition("\t")
        is_link = details.startswith("120000 ") and (place / path).is_symlink()
        if is_link and path not in files:
            yield path, True


def leads_through_symlink(top: Path, path: Path, known: set[Path]) -> bool:
    """Whether a directory between `top` and the last name of a path is a symlink.

    `known` collects directories that are none, for the next call with the same `top`.
    """
    passed = []
    for directory in path.parents:
        if directory == top or directory in known:
            break
        if directory.is_symlink():
            return True
        passed.append(directory)
    known.update(passed)
    return False


def moved(path: str, moves: Mapping[str, Path]) -> str | None:
    """The new path for an old one, or None if it isn't in the restored Project."""
    for old in (path, *map(str, PurePosixPath(path).parents)):
        if old in moves:
            return os.path.join(moves[old], os.path.relpath(path, old)).removesuffix(
                "/."
            )
    return None


def _repoint(link: Path, target: str) -> None:
    info = os.lstat(link)
    link.unlink()
    link.symlink_to(target)
    if os.utime in os.supports_follow_symlinks:
        times = (info.st_atime_ns, info.st_mtime_ns)
        os.utime(link, ns=times, follow_symlinks=False)
