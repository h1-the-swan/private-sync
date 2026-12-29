"""Find what an Archive has that a Project on this machine doesn't."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive_reader import ArchiveError, NoSpaceError
from private_sync.checked_archive import CheckedArchive, open_archive
from private_sync.compare_commits import HistoryComparison, compare_history
from private_sync.compare_files import Difference, FileComparison, compare_files
from private_sync.exclusive_run import private_directory
from private_sync.git_status import GitError
from private_sync.layers import SMALL_PRIVATE, UNSAVED
from private_sync.manifest_reader import Manifest
from private_sync.parallel import in_parallel
from private_sync.project import Project, resolve_project
from private_sync.restored_links import moved
from private_sync.saved_state import (
    GIT_CRYPT_KEYS,
    GIT_DIRECTORY,
    LFS_OBJECTS,
    NESTED,
)

# What the comparison needs to have on disk.
_OF_GIT = re.compile(
    rf"(?:{NESTED}/[0-9]+/)?{GIT_DIRECTORY}/(?!{LFS_OBJECTS}/|.*{GIT_CRYPT_KEYS}/)"
)


@dataclass(kw_only=True)
class RepositoryComparison:
    """The history of the Project or of one nested repository, compared with `project`.

    That is a plain directory if there is no repository here.
    """

    manifest: Manifest
    project: Project
    history: HistoryComparison


@dataclass(kw_only=True)
class Comparison(RepositoryComparison):
    """What is missing or different here. `archive` and `private_key_file` are as the
    user named them. `files` has those of nested repositories too."""

    archive: Path
    private_key_file: Path | None
    files: FileComparison
    nested: list[RepositoryComparison] = field(default_factory=list)

    @property
    def unsaved(self) -> list[Difference]:
        return self._in_layer(UNSAVED.name)

    @property
    def private(self) -> list[Difference]:
        return self._in_layer(SMALL_PRIVATE.name)

    @property
    def others(self) -> list[Difference]:
        """Those in the later Layers, which are mostly large or can be made again."""
        listed = (UNSAVED.name, SMALL_PRIVATE.name)
        return [item for item in self.files.differences if item.layer not in listed]

    def _in_layer(self, name: str) -> list[Difference]:
        return [item for item in self.files.differences if item.layer == name]

    @property
    def has_problems(self) -> bool:
        """Whether the comparison could lack something, or list too much."""
        return bool(
            self.manifest.problems
            or self.files.unreadable
            or any(
                it.history.base_missing
                or it.history.on_remote
                or it.history.stash_error
                for it in (self, *self.nested)
            )
        )


def compare_archive(
    archive: Path, project: Path, private_key_file: Path | None
) -> Comparison:
    """Compare an Archive with the Project of a path. Writes nothing to the Project.

    Only what git has saved is unpacked, into a private directory. The other files are
    compared by their checksums. Raises ArchiveError, EncryptionError or ProjectError.
    """
    here = resolve_project(project)
    try:
        with private_directory([here.root, *here.separate_directories]) as temporary:
            root = temporary / "archive"
            root.mkdir(mode=0o700)
            checked = open_archive(
                archive,
                private_key_file,
                root,
                is_wanted=lambda path: _OF_GIT.match(path) is not None,
            )
            places = _find_checkouts(checked.manifest, here)
            moves = _find_moves(checked.manifest, here, places)

            def compare(
                item: tuple[int, CheckedArchive],
            ) -> tuple[RepositoryComparison, FileComparison]:
                number, saved = item
                project = here
                if number:
                    project = _find_nested(saved.manifest, places, moves)
                files = compare_files(saved, project, places, moves)
                directory = temporary / f"repository-{number}.git"
                history = compare_history(saved, project, directory)
                found = RepositoryComparison(
                    manifest=saved.manifest, project=project, history=history
                )
                return found, files

            (outer, files), *nested = in_parallel(
                compare, enumerate(checked.repositories)
            )
            for _, of_nested in nested:
                files.add(of_nested)
            files.differences.sort(key=lambda item: item.path)
            return Comparison(
                manifest=outer.manifest,
                project=here,
                history=outer.history,
                archive=archive,
                private_key_file=private_key_file,
                files=files,
                nested=[found for found, _ in nested],
            )
    except NoSpaceError as exc:
        message = f"{exc}. XDG_CACHE_HOME can name a directory on another drive"
        raise ArchiveError(message) from exc
    except GitError as exc:
        raise ArchiveError(f"the git history can't be compared: {exc}") from exc
    except OSError as exc:
        raise ArchiveError(f"can't compare the Archive: {exc}") from exc


def _find_checkouts(manifest: Manifest, here: Project) -> dict[str, Path]:
    """Where the Checkouts in the Archive are here, by their directories in it.

    That is the main checkout, or the worktree with the same name in git. One of a
    nested repository is at the same path inside of its outer Checkout. Leaves out those
    that aren't here.
    """
    by_name = {checkout.worktree: checkout.path for checkout in here.checkouts}
    places = {
        saved.directory: by_name[saved.worktree]
        for saved in manifest.checkouts
        if saved.is_included and saved.worktree in by_name
    }
    outer = dict(places)
    for nested in manifest.nested:
        for saved in nested.checkouts:
            for directory, root in outer.items():
                inside = saved.directory.removeprefix(f"{directory}/")
                if inside != saved.directory and _is_real_directory(root / inside):
                    places[saved.directory] = root / inside
    return places


def _find_moves(
    manifest: Manifest, here: Project, places: Mapping[str, Path]
) -> dict[str, Path]:
    """The places here of the directories that the Project had."""
    moves = {manifest.path: here.root}
    if manifest.git_directory is not None and here.git_directory is not None:
        moves[manifest.git_directory] = here.git_directory
    for saved in manifest.checkouts:
        if saved.path is not None and saved.directory in places:
            moves[saved.path] = places[saved.directory]
    return moves


def _find_nested(
    manifest: Manifest, places: Mapping[str, Path], moves: Mapping[str, Path]
) -> Project:
    """The repository here in the place of a nested one, or else a plain directory."""
    for saved in manifest.checkouts:
        if saved.directory in places:
            return resolve_project(places[saved.directory])
    # A bare one, or one that a removed submodule left behind.
    place = moved(manifest.path, moves)
    if place is not None and _is_real_directory(Path(place)):
        found = resolve_project(Path(place))
        if found.is_repository:
            return found
    return Project(Path(manifest.path), None, None)


def _is_real_directory(path: Path) -> bool:
    """False behind a symlink, which leads to something else."""
    return path.is_dir() and os.path.realpath(path) == str(path)
