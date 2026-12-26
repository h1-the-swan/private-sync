"""Check that an Archive is complete and usable, without keeping anything of it."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive_reader import ArchiveError, NoSpaceError
from private_sync.checked_archive import open_archive
from private_sync.git_status import GitError
from private_sync.manifest_reader import Manifest
from private_sync.rebuild import check_objects, rebuild_repository
from private_sync.user_directories import private_directory


@dataclass
class Verification:
    """An intact Archive. It is incomplete if the manifest or `problems` say so.

    `odd_objects` is what `git fsck` says about objects that are complete, but break a
    rule of git's format, or None.
    """

    manifest: Manifest
    problems: list[str] = field(default_factory=list)
    odd_objects: str | None = None

    @property
    def has_problems(self) -> bool:
        return bool(self.manifest.problems or self.problems)


def verify_archive(archive: Path, private_key_file: Path | None) -> Verification:
    """Unpack an Archive, check every file, and rebuild and check its history.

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
                repository = temporary / "repository.git"
                result.problems = rebuild_repository(checked, repository).problems
                result.odd_objects = check_objects(repository)
            return result
    except NoSpaceError as exc:
        message = f"{exc}. XDG_CACHE_HOME can name a directory on another drive"
        raise ArchiveError(message) from exc
    except GitError as exc:
        raise ArchiveError(f"the git history can't be rebuilt: {exc}") from exc
    except OSError as exc:
        raise ArchiveError(f"can't unpack the Archive: {exc}") from exc
