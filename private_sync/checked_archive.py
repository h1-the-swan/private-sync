"""Open an Archive and compare everything in it with its manifest."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from private_sync.archive import SavedFile
from private_sync.archive_places import check_places
from private_sync.archive_reader import ArchiveError, UnpackedArchive, unpack_archive
from private_sync.backup_record import MANIFEST, NOT_INCLUDED, RESTORE
from private_sync.manifest_reader import Manifest, parse_manifest
from private_sync.paths import display_path, name_some
from private_sync.saved_state import GIT_DIRECTORY

_MAX_DIFFERENCES = 10


@dataclass
class CheckedArchive:
    """An unpacked Archive whose files are all there and match their checksums.

    `whole` is the manifest of the Archive, also if this is only about a nested
    repository. That one has all files of Checkouts.
    """

    manifest: Manifest
    unpacked: UnpackedArchive
    whole: Manifest

    @property
    def root(self) -> Path:
        """Where `git/` is, which a nested repository has for itself."""
        return self.unpacked.root / self.manifest.directory

    @property
    def git_directory(self) -> str:
        """The path of `git/` in the Archive."""
        return "/".join(filter(None, (self.manifest.directory, GIT_DIRECTORY)))

    @property
    def repositories(self) -> list[CheckedArchive]:
        """The Archive itself, and what it has of each nested repository."""
        nested = [replace(self, manifest=manifest) for manifest in self.manifest.nested]
        return [self, *nested]

    @property
    def left_out(self) -> list[str]:
        """What a user has to know about files that weren't unpacked for their names."""
        names = self.unpacked.left_out
        if not names:
            return []
        return [
            "files that aren't restored, because some file systems take a name in "
            f"their path for `.git`: {name_some(names)}. `tar` can unpack them"
        ]

    def forget_left_out(self) -> None:
        """Take the same files out of the manifest."""
        for name in self.unpacked.left_out:
            self.manifest.leave_out(name)


def open_archive(
    archive: Path,
    private_key_file: Path | None,
    root: Path,
    is_wanted: Callable[[str], bool] | None = None,
) -> CheckedArchive:
    """Unpack an Archive into `root`, an empty private directory, and check it.

    With `is_wanted`, only the files whose path in the Archive it accepts are written.
    All of them are still checked.

    Raises ArchiveError, EncryptionError or OSError.
    """
    is_needed = is_wanted and (lambda name: name == MANIFEST or is_wanted(name))
    unpacked = unpack_archive(archive, private_key_file, root, is_needed)
    if not _is_plain_file(unpacked.files.get(MANIFEST)):
        raise ArchiveError(
            f"{display_path(str(archive))} isn't a complete Archive: it has no "
            f"{MANIFEST}"
        )
    manifest = parse_manifest((root / MANIFEST).read_bytes())
    differences = list(_differences(manifest, unpacked.files))
    if differences:
        shown = differences[:_MAX_DIFFERENCES]
        if len(differences) > len(shown):
            shown.append(f"and {len(differences) - len(shown):,} more")
        raise ArchiveError(
            "the Archive is damaged. Its content doesn't match its manifest:\n  "
            + "\n  ".join(shown)
        )
    check_places(manifest, unpacked.directories)
    return CheckedArchive(manifest, unpacked, manifest)


def _differences(manifest: Manifest, found: dict[str, SavedFile]) -> Iterator[str]:
    documents = (MANIFEST, NOT_INCLUDED, RESTORE)
    for name in documents:
        if not _is_plain_file(found.get(name)):
            yield f"missing: {name}"
    expected = dict(manifest.files)
    for repository in (manifest, *manifest.nested):
        of_git = dict(repository.git_files)
        if repository.bundle is not None and repository.saved_bundle is not None:
            of_git[repository.bundle] = repository.saved_bundle
        if repository.git_copy is not None:
            of_git |= repository.git_copy.files
        place = f"{repository.directory}/" if repository.directory else ""
        expected |= {f"{place}{path}": saved for path, saved in of_git.items()}
    for path, saved in sorted(expected.items()):
        if path not in found:
            yield f"missing: {display_path(path)}"
        elif found[path] != saved:
            yield f"changed: {display_path(path)}"
    for path in sorted(found.keys() - expected.keys() - set(documents)):
        yield f"not in the manifest: {display_path(path)}"


def _is_plain_file(file: SavedFile | None) -> bool:
    return file is not None and file.target is None
