"""Find what an Archive has that a Project on this machine doesn't."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from private_sync.archive_reader import ArchiveError, NoSpaceError
from private_sync.checked_archive import open_archive
from private_sync.compare_commits import HistoryComparison, compare_history
from private_sync.compare_files import Difference, FileComparison, compare_files
from private_sync.exclusive_run import private_directory
from private_sync.git_status import GitError
from private_sync.layers import SMALL_PRIVATE, UNSAVED
from private_sync.manifest_reader import Manifest
from private_sync.project import Project, resolve_project
from private_sync.saved_state import GIT_CRYPT_KEYS, GIT_DIRECTORY, LFS_OBJECTS


@dataclass
class Comparison:
    """What is missing or different here. `archive` and `private_key_file` are as the
    user named them."""

    archive: Path
    private_key_file: Path | None
    manifest: Manifest
    project: Project
    history: HistoryComparison = field(default_factory=HistoryComparison)
    files: FileComparison = field(default_factory=FileComparison)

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
        """Whether something could be missing from the comparison."""
        return bool(
            self.manifest.problems
            or self.files.unreadable
            or self.history.base_missing
            or self.history.on_remote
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
                is_wanted=lambda path: (
                    path.startswith(f"{GIT_DIRECTORY}/")
                    and not path.startswith(
                        tuple(
                            f"{GIT_DIRECTORY}/{name}/"
                            for name in (LFS_OBJECTS, GIT_CRYPT_KEYS)
                        )
                    )
                ),
            )
            return Comparison(
                archive,
                private_key_file,
                checked.manifest,
                here,
                files=compare_files(checked, here),
                history=compare_history(checked, here, temporary / "repository.git"),
            )
    except NoSpaceError as exc:
        message = f"{exc}. XDG_CACHE_HOME can name a directory on another drive"
        raise ArchiveError(message) from exc
    except GitError as exc:
        raise ArchiveError(f"the git history can't be compared: {exc}") from exc
    except OSError as exc:
        raise ArchiveError(f"can't compare the Archive: {exc}") from exc
