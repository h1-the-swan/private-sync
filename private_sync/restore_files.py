"""Unpack only the named files and directories of an Archive, as plain files."""

from __future__ import annotations

import os
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive_reader import ArchiveError
from private_sync.bare_repositories import disarm_repositories
from private_sync.checked_archive import CheckedArchive, open_archive
from private_sync.equal_problems import Problem
from private_sync.manifest_reader import Manifest
from private_sync.paths import display_path
from private_sync.restore import finish_files, restoring_into


@dataclass
class RestoredFiles:
    """Files that were unpacked below `destination`, under their paths in the Archive.

    `size` is their bytes, and `symlinks` has where each of them leads.
    """

    manifest: Manifest
    destination: Path
    paths: list[str]
    size: int
    symlinks: dict[str, str]
    problems: list[Problem] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return bool(self.manifest.problems or self.problems)


def restore_files(
    archive: Path,
    destination: Path,
    private_key_file: Path | None,
    paths: Sequence[str],
    *,
    before_finishing: Callable[[], None] = lambda: None,
) -> RestoredFiles:
    """Unpack what `paths` name into `destination`, which must be empty or not exist.

    A path is one in the Archive, such as `main/notes.txt`. That of a directory stands
    for everything in it. The whole Archive is checked, but only these files are
    written. After a failure, `destination` is as it was before. Raises ArchiveError or
    EncryptionError.
    """
    named = dict.fromkeys(map(_path_in_archive, paths))
    with restoring_into(destination, before_finishing) as new:
        checked = open_archive(
            archive,
            private_key_file,
            new.unfinished,
            is_wanted=lambda path: _is_named(path, named),
        )
        found = _find(checked, named)
        for name in sorted({path.partition("/")[0] for path in found}):
            new.created.append(new.destination / name)
            os.replace(new.unfinished / name, new.destination / name)
        problems = checked.left_out + disarm_repositories([new.destination], [])
        problems += finish_files(
            checked.unpacked, new.destination, new.destination.joinpath
        )
        files = checked.unpacked.files
        return RestoredFiles(
            checked.manifest,
            new.destination,
            found,
            sum(files[path].size for path in found),
            {
                path: target
                for path in found
                if (target := files[path].target) is not None
            },
            list(map(Problem, problems)),
        )


def _path_in_archive(path: str) -> str:
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if path.startswith("/") or not parts or ".." in parts:
        raise ArchiveError(
            f"{display_path(path) or 'an empty text'} isn't a path in an Archive. "
            "Those start with main/ or worktrees/<name>/, as `compare` prints them"
        )
    return "/".join(parts)


def _is_named(path: str, named: Collection[str]) -> bool:
    """Whether a path or a directory above it is one of those named."""
    while path and path not in named:
        path = path.rpartition("/")[0]
    return bool(path)


def _find(checked: CheckedArchive, named: Collection[str]) -> list[str]:
    """The files that the paths stand for. Raises ArchiveError if one has none."""
    found = sorted(path for path in checked.unpacked.files if _is_named(path, named))
    there = set(found)
    for path in found:
        while path := path.rpartition("/")[0]:
            there.add(path)
    left_out = set(checked.unpacked.left_out)
    if found and left_out.issuperset(found):
        raise ArchiveError("; ".join(checked.left_out))
    absent = [display_path(path) for path in named if path not in there]
    if absent:
        raise ArchiveError(
            f"the Archive has no {', '.join(absent)}. Files that git had without "
            "changes are only in its history, so they need a full restore"
        )
    return [path for path in found if path not in left_out]
