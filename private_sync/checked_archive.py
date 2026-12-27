"""Open an Archive and compare everything in it with its manifest."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from private_sync.archive import SavedFile
from private_sync.archive_reader import ArchiveError, UnpackedArchive, unpack_archive
from private_sync.backup_record import MANIFEST, NOT_INCLUDED, RESTORE
from private_sync.manifest_reader import Manifest, parse_manifest
from private_sync.paths import display_path

_MAX_DIFFERENCES = 10


@dataclass
class CheckedArchive:
    """An unpacked Archive whose files are all there and match their checksums."""

    manifest: Manifest
    unpacked: UnpackedArchive

    @property
    def root(self) -> Path:
        return self.unpacked.root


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
    return CheckedArchive(manifest, unpacked)


def _differences(manifest: Manifest, found: dict[str, SavedFile]) -> Iterator[str]:
    documents = (MANIFEST, NOT_INCLUDED, RESTORE)
    for name in documents:
        if not _is_plain_file(found.get(name)):
            yield f"missing: {name}"
    expected = manifest.files | manifest.git_files
    if manifest.bundle is not None and manifest.saved_bundle is not None:
        expected[manifest.bundle] = manifest.saved_bundle
    if manifest.git_copy is not None:
        expected |= manifest.git_copy.files
    for path, saved in sorted(expected.items()):
        if path not in found:
            yield f"missing: {display_path(path)}"
        elif found[path] != saved:
            yield f"changed: {display_path(path)}"
    for path in sorted(found.keys() - expected.keys() - set(documents)):
        yield f"not in the manifest: {display_path(path)}"


def _is_plain_file(file: SavedFile | None) -> bool:
    return file is not None and file.target is None
