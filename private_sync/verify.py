"""Check that an Archive is complete and usable, without keeping anything of it."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive_reader import ArchiveError, NoSpaceError
from private_sync.checked_archive import open_archive
from private_sync.damaged_repository import rebuild_damaged
from private_sync.exclusive_run import private_directory
from private_sync.git_history import check_objects
from private_sync.git_settings import read_settings
from private_sync.git_status import GitError
from private_sync.lfs_objects import checked_out_objects
from private_sync.manifest_reader import Manifest
from private_sync.rebuild import BaseMissing, rebuild_repository
from private_sync.saved_state import (
    GIT_COPY,
    STATE,
    WORKTREE_CONFIG,
    Operation,
    git_files_directory,
    operations,
)
from private_sync.state_restorer import TreeMissing, load_index


@dataclass
class Verification:
    """An intact Archive. It is incomplete if the manifest or `problems` say so.

    `odd_objects` is what `git fsck` says about objects that are complete, but break a
    rule of git's format, or None. `in_progress` is by the directory of a Checkout in
    the Archive. `base_missing` is why the history wasn't checked, if it needs commits
    from a remote.
    """

    manifest: Manifest
    problems: list[str] = field(default_factory=list)
    odd_objects: str | None = None
    in_progress: dict[str, list[Operation]] = field(default_factory=dict)
    base_missing: BaseMissing | None = None

    @property
    def has_problems(self) -> bool:
        return bool(self.manifest.problems or self.problems)


def verify_archive(
    archive: Path, private_key_file: Path | None, base: Path | None = None
) -> Verification:
    """Unpack an Archive, check every file, and rebuild and check its history
    and staged content. An Archive with only unpushed commits needs `base` for the
    latter, which is that of `rebuild_repository`.

    Raises ArchiveError or EncryptionError if anything is wrong with it, or if it can't
    be checked here.
    """
    try:
        with private_directory() as temporary:
            root = temporary / "archive"
            root.mkdir(mode=0o700)
            checked = open_archive(archive, private_key_file, root)
            result = Verification(checked.manifest)
            if checked.manifest.includes_history:
                checked_out_objects(root, checked.manifest.files)
                repository = temporary / "repository.git"
                try:
                    rebuilt = rebuild_repository(
                        checked, repository, base, temporary=True
                    )
                except BaseMissing as exc:
                    if base is not None:
                        message = f"the history can't be checked: {exc}"
                        raise ArchiveError(message) from exc
                    result.base_missing = exc
                    return result
                result.problems = rebuilt.problems
                result.problems += [
                    f"{name} can't be restored, because {commit} isn't there"
                    for name, commit in rebuilt.lacking.items()
                ]
                record = checked.manifest.git
                assert record is not None
                result.odd_objects = check_objects(repository, record)
                for checkout in checked.manifest.checkouts:
                    files = root / git_files_directory(checkout.directory)
                    if checkout.head is not None:
                        try:
                            load_index(
                                repository,
                                checkout.head,
                                files,
                                is_partial=record.is_partial,
                            )
                        except TreeMissing as exc:
                            result.problems.append(f"{checkout.directory}: {exc}")
                    if (files / WORKTREE_CONFIG).exists():
                        read_settings(files / WORKTREE_CONFIG, isolated=True)
                    found = operations(files / STATE)
                    if found:
                        result.in_progress[checkout.directory] = found
            if checked.manifest.git_copy is not None:
                included = [it.worktree for it in checked.manifest.checkouts]
                damaged = rebuild_damaged(
                    root / GIT_COPY,
                    temporary / "from-copy",
                    temporary / "repository.git",
                    [name for name in included if name is not None],
                )
                result.problems = damaged.problems
            return result
    except NoSpaceError as exc:
        message = f"{exc}. XDG_CACHE_HOME can name a directory on another drive"
        raise ArchiveError(message) from exc
    except GitError as exc:
        raise ArchiveError(f"the git history can't be rebuilt: {exc}") from exc
    except OSError as exc:
        raise ArchiveError(f"can't unpack the Archive: {exc}") from exc
