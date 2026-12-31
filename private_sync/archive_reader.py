"""Unpack an Archive into a private directory, trusting nothing in it.

`age` doesn't show who made an Archive, so it is handled like a file from a stranger.
Entries are written with this module's own code, because what tarfile's extraction
checks differs between Python versions.
"""

from __future__ import annotations

import errno
import gzip
import hashlib
import os
import re
import shutil
import stat
import tarfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from private_sync import encryption
from private_sync.archive import SavedFile
from private_sync.git_names import git_name_in
from private_sync.paths import display_path

_BLOCK_SIZE = 1024 * 1024
_GZIP_SIGNATURE = b"\x1f\x8b"
# tarfile reads headers into memory whole, and a header can claim any size. This is far
# more than the names of one entry take.
_MAX_HEADER_BYTES = 8 * 1024 * 1024
# Linux allows half of this for a path, and macOS less. The work for a path grows with
# the square of its length.
_MAX_NAME = 8192


class ArchiveError(Exception):
    """An Archive is damaged, isn't one, or can't be used here."""


class NoSpaceError(ArchiveError):
    """There is no room to unpack an Archive."""

    def in_cache(self) -> ArchiveError:
        """What to raise if the Archive was unpacked in the cache directory."""
        return ArchiveError(
            f"{self}. XDG_CACHE_HOME can name a directory on another drive"
        )


@dataclass(frozen=True, slots=True)
class Metadata:
    """The mode and modification time that an entry records."""

    mode: int
    mtime_ns: int


@dataclass
class UnpackedArchive:
    """The content of an Archive in `root`, by path in the Archive.

    Files have the mode and time that the Archive records, which `metadata` has too.
    Directories are open only to the user, and `directories` has what is recorded for
    them. Nothing here has been compared with the manifest. `lost_modes` are files that
    didn't get the mode in the Archive: the file system refused it, or it would let
    others run the file with the user's rights. `left_out` are files that aren't in
    `root`, because some file system could take a name in their path for `.git`.
    """

    root: Path
    files: dict[str, SavedFile] = field(default_factory=dict)
    metadata: dict[str, Metadata] = field(default_factory=dict)
    directories: dict[str, Metadata] = field(default_factory=dict)
    lost_modes: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)


def unpack_archive(
    archive: Path,
    private_key_file: Path | None,
    root: Path,
    is_wanted: Callable[[str], bool] | None = None,
) -> UnpackedArchive:
    """Unpack everything into `root`, an empty directory that only the user can access.

    With `is_wanted`, only files whose path in the Archive it accepts are written. The
    others are read and checked in the same way, and are in the result too.

    An unencrypted Archive needs no private key. If this raises ArchiveError,
    EncryptionError or OSError, what is in `root` can't be trusted.
    """
    unpacked = UnpackedArchive(root)
    try:
        # `age` goes on from the position of the file itself, which a buffer hides.
        file = open(archive, "rb", buffering=0)
    except OSError as exc:
        where = display_path(str(archive))
        raise ArchiveError(f"can't read {where}: {exc.strerror}") from exc
    with file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ArchiveError(f"{display_path(str(archive))} isn't a file")
        signature = file.read(encryption.SIGNATURE_LENGTH)
        file.seek(0)
        is_encrypted = encryption.is_encrypted(signature)
        if not is_encrypted and not signature.startswith(_GZIP_SIGNATURE):
            raise ArchiveError(f"{display_path(str(archive))} isn't an Archive")
        if is_encrypted and private_key_file is None:
            raise ArchiveError(
                "this Archive is encrypted. Name the file with your private key with "
                "`--key FILE`"
            )
        if is_wanted is None:
            # Compressed content is hardly ever smaller once it is unpacked.
            check_space(root, os.fstat(file.fileno()).st_size)
        if is_encrypted:
            assert private_key_file is not None
            with encryption.decrypting(file, private_key_file) as stream:
                _Unpacker(unpacked, is_wanted).run(stream)
        else:
            _Unpacker(unpacked, is_wanted).run(file)
    return unpacked


def check_space(directory: Path, size: int) -> None:
    """Raise ArchiveError if a directory has no room for `size` more bytes."""
    usage = shutil.disk_usage(directory)
    if usage.total and usage.free < size:
        raise _no_space(directory, size, usage.free)


def _no_space(directory: Path, size: int, free: int) -> NoSpaceError:
    return NoSpaceError(
        f"there isn't enough free space to unpack the Archive in "
        f"{display_path(str(directory.parent))}: at least {size:,} more bytes are "
        f"needed, and {free:,} are free. An Archive is often several times larger once "
        "it is unpacked"
    )


class _StrictEntry(tarfile.TarInfo):
    """tarfile takes a damaged header for the end of the tar file."""

    @classmethod
    def fromtarfile(cls, tar: tarfile.TarFile) -> tarfile.TarInfo:
        try:
            return super().fromtarfile(tar)
        except tarfile.EOFHeaderError:
            raise
        except tarfile.HeaderError as exc:
            raise ArchiveError(f"the Archive is damaged: {exc}") from exc


class _Content:
    """The decompressed stream, watched while tarfile reads a header from it."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._left: int | None = None

    @contextmanager
    def reading_header(self) -> Iterator[None]:
        self._left = _MAX_HEADER_BYTES
        yield
        self._left = None

    def read(self, size: int) -> bytes:
        content = self._stream.read(size)
        if self._left is not None:
            if not content:
                # A complete tar file has a marker at its end, and this comes before it.
                raise ArchiveError("the Archive is cut short")
            self._left -= len(content)
            if self._left < 0:
                raise ArchiveError("the Archive is damaged: a header is too large")
        return content


class _Unpacker:
    def __init__(
        self, unpacked: UnpackedArchive, is_wanted: Callable[[str], bool] | None
    ) -> None:
        self._unpacked = unpacked
        self._is_wanted = is_wanted
        self._root = str(unpacked.root)
        # Every directory made here, so that nothing is written through a symlink.
        self._made: set[str] = set()
        # Every path that has another one below it, whether it is written or not.
        self._above: set[str] = set()

    def run(self, stream: BinaryIO) -> None:
        """Read a compressed tar stream to its very end, where its checksum is."""
        try:
            with gzip.GzipFile(fileobj=stream, mode="rb") as decompressed:
                self._read_tar(_Content(decompressed))
        except (EOFError, gzip.BadGzipFile, zlib.error, tarfile.TarError) as exc:
            raise ArchiveError(f"the Archive is damaged or cut short: {exc}") from exc
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                free = shutil.disk_usage(self._root).free
                raise _no_space(self._unpacked.root, 1, free) from exc
            raise

    def _read_tar(self, content: _Content) -> None:
        with content.reading_header():
            tar = tarfile.open(
                fileobj=content,
                mode="r|",
                bufsize=_BLOCK_SIZE,
                tarinfo=_StrictEntry,
                encoding="utf-8",
                errors="surrogateescape",
            )
        with tar:
            while True:
                with content.reading_header():
                    entry = tar.next()
                if entry is None:
                    break
                tar.members.clear()  # tarfile would keep them all.
                self._add(tar, entry)
            # One of the two empty blocks at the end has been read.
            size = 0
            while rest := tar.fileobj.read(_BLOCK_SIZE):
                size += len(rest)
                if rest.strip(b"\0"):
                    raise ArchiveError(
                        "the Archive is damaged: it goes on after its end"
                    )
            if size < tarfile.BLOCKSIZE:
                raise ArchiveError("the Archive is cut short")

    def _add(self, tar: tarfile.TarFile, entry: tarfile.TarInfo) -> None:
        name = entry.name
        self._check_name(name)
        if name in self._unpacked.files or name in self._unpacked.directories:
            raise _rejected(name, "is in it twice")
        if name in self._above and not entry.isdir():
            raise _rejected(name, "is a directory and something else at once")
        self._check_above(name)
        is_wanted = self._is_wanted is None or self._is_wanted(name)
        # In such a place, a file could make git run a program.
        is_left_out = git_name_in(name) is not None
        metadata = Metadata(stat.S_IMODE(entry.mode), _mtime_ns(entry))
        if entry.isdir():
            if is_left_out:
                return
            if is_wanted:
                self._make_directory(name)
            self._unpacked.directories[name] = metadata
            return
        if entry.size < 0 or entry.issparse() or not (entry.isreg() or entry.issym()):
            raise _rejected(name, "is neither a plain file, a directory nor a symlink")
        if entry.issym() and (not entry.linkname or "\0" in entry.linkname):
            raise _rejected(name, "is a symlink that leads nowhere")
        if is_left_out:
            self._unpacked.left_out.append(name)
        if is_wanted and not is_left_out:
            saved = self._write(tar, entry, metadata)
        elif entry.issym():
            saved = _saved_symlink(entry.linkname)
        else:
            saved = _copy_content(tar, entry, None)
        self._unpacked.files[name] = saved
        self._unpacked.metadata[name] = metadata

    def _check_name(self, name: str) -> None:
        if len(name) > _MAX_NAME:
            raise ArchiveError(
                "the Archive can't be trusted: it has a path that is too long to exist"
            )
        parts = name.split("/")
        if name.startswith("/"):
            raise _rejected(name, "has an absolute path")
        if ".." in parts:
            raise _rejected(name, "would be outside of the destination")
        if "" in parts or "." in parts or "\0" in name:
            raise _rejected(name, "has a damaged name")
        if ".git" in parts:
            # No Archive has it, because a repository in it is stored in another way.
            raise _rejected(name, "has a name that belongs to git")

    def _check_above(self, name: str) -> None:
        """Refuse a path below one that is a file."""
        files = self._unpacked.files
        above = name.rpartition("/")[0]
        while above and above not in self._above:
            if above in files:
                what = "file" if files[above].target is None else "symlink"
                raise _rejected(above, f"is a {what} and a directory at once")
            self._above.add(above)
            above = above.rpartition("/")[0]

    def _make_directory(self, name: str) -> None:
        missing = []
        while name and name not in self._made:
            missing.append(name)
            name = name.rpartition("/")[0]
        for name in reversed(missing):
            try:
                os.mkdir(os.path.join(self._root, name), 0o700)
            except FileExistsError as exc:
                raise _clash(name) from exc
            self._made.add(name)

    def _write(
        self, tar: tarfile.TarFile, entry: tarfile.TarInfo, meta: Metadata
    ) -> SavedFile:
        self._make_directory(entry.name.rpartition("/")[0])
        path = os.path.join(self._root, entry.name)
        try:
            if entry.issym():
                os.symlink(entry.linkname, path)
                saved = _saved_symlink(entry.linkname)
            else:
                saved = self._write_file(tar, entry, path, meta)
        except FileExistsError as exc:
            raise _clash(entry.name) from exc
        _set_time(path, meta.mtime_ns)
        return saved

    def _write_file(
        self, tar: tarfile.TarFile, entry: tarfile.TarInfo, path: str, meta: Metadata
    ) -> SavedFile:
        check_space(self._unpacked.root, entry.size)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with open(os.open(path, flags, 0o600), "wb") as file:
            saved = _copy_content(tar, entry, file)
            is_kept = not meta.mode & (stat.S_ISUID | stat.S_ISGID)
            try:
                os.fchmod(file.fileno(), meta.mode & 0o777)
            except PermissionError:
                is_kept = False
        if not is_kept:
            self._unpacked.lost_modes.append(entry.name)
        return saved


def _copy_content(
    tar: tarfile.TarFile, entry: tarfile.TarInfo, file: BinaryIO | None
) -> SavedFile:
    """Read a file to its end, and write it to `file` if there is one."""
    checksum = hashlib.sha256()
    content = tar.extractfile(entry)
    assert content is not None
    left = entry.size
    while left:
        block = content.read(min(left, _BLOCK_SIZE))
        if not block:
            raise ArchiveError("the Archive is cut short")
        checksum.update(block)
        if file is not None:
            file.write(block)
        left -= len(block)
    return SavedFile(entry.size, checksum.hexdigest())


def _saved_symlink(target: str) -> SavedFile:
    return SavedFile(len(os.fsencode(target)), target=target)


def _clash(name: str) -> ArchiveError:
    return _rejected(
        name,
        "has the same name as another one on this file system, which may not tell "
        "upper from lower case. Use a directory on another one",
    )


def _rejected(name: str, reason: str) -> ArchiveError:
    return ArchiveError(f"the Archive can't be trusted: {display_path(name)} {reason}")


def _mtime_ns(entry: tarfile.TarInfo) -> int:
    # tarfile makes a float of this, which can't hold nanoseconds.
    text = entry.pax_headers.get("mtime", str(entry.mtime))
    match = re.fullmatch(r"(-?)(\d{1,12})(?:\.(\d+))?", text, re.ASCII)
    if match is None:
        raise _rejected(entry.name, "has a damaged modification time")
    sign, seconds, fraction = match.groups()
    nanoseconds = int(seconds) * 10**9 + int((fraction or "")[:9].ljust(9, "0"))
    return -nanoseconds if sign else nanoseconds


def _set_time(path: str, mtime_ns: int) -> None:
    if os.utime in os.supports_follow_symlinks:
        try:
            os.utime(path, ns=(mtime_ns, mtime_ns), follow_symlinks=False)
        except (OSError, OverflowError):
            pass  # Some file systems can't hold every time.
