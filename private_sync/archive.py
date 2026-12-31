"""Write an Archive to a Target, under its final name only once it is complete."""

from __future__ import annotations

import errno
import gzip
import hashlib
import io
import os
import stat
import tarfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import BinaryIO

from private_sync import encryption
from private_sync.checkout import UNREADABLE, Notice
from private_sync.exclusive_run import ExclusiveRun

CHANGED = "changed"
VANISHED = "vanished"

_BLOCK_SIZE = 1024 * 1024
_COMPRESSION_LEVEL = 6
_PARTIAL_SUFFIX = ".partial"
_DATE_FORMAT = "%Y-%m-%dT%H%M%SZ"

# What a file system says that can't sync a directory.
_NOT_SUPPORTED = {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}


@dataclass(frozen=True)
class ArchiveName:
    """Everything in the name of an Archive apart from its date and time."""

    project: str
    cut_off: str
    include_worktrees: bool
    is_encrypted: bool

    def at(self, created: datetime) -> str:
        """The name of one Archive. The time is in UTC, so that names sort by age."""
        return f"{self._start}{created.strftime(_DATE_FORMAT)}{self._end}"

    def date_in(self, file_name: str) -> datetime | None:
        """The date and time if `at` gives exactly this file name for it, or None."""
        date = file_name.removeprefix(self._start).removesuffix(self._end)
        try:
            created = datetime.strptime(date, _DATE_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            return None
        return created if self.at(created) == file_name else None

    @property
    def _start(self) -> str:
        return f"{self.project}_"

    @property
    def _end(self) -> str:
        worktrees = "" if self.include_worktrees else "_no-worktrees"
        suffix = encryption.SUFFIX if self.is_encrypted else ""
        return f"_{self.cut_off}{worktrees}.tar.gz{suffix}"


@dataclass(frozen=True, slots=True)
class SavedFile:
    """The content of a file in an Archive. `target` is where a symlink leads.

    `size` and `sha256` describe what is in the Archive, which can differ from the
    source if the file changed while it was read. `sha256` is None for a symlink.
    """

    size: int
    sha256: str | None = None
    target: str | None = None


@dataclass(frozen=True, slots=True)
class CopyResult:
    """What happened to a file. `saved` is None if nothing of it is in the Archive.

    `notice` says what went wrong, if anything did, and has the code CHANGED, VANISHED
    or UNREADABLE. Its path is the one in the Checkout.
    """

    saved: SavedFile | None
    notice: Notice | None = None


class ArchiveWriter:
    """Adds entries to an Archive. Names use "/" and can hold any byte.

    An OSError from these methods means that the Archive can't be written. One from
    reading a source file ends up in a CopyResult. `size` is that of the Archive, once
    it is complete.
    """

    def __init__(self, tar: tarfile.TarFile, path: Path, created: datetime) -> None:
        self.path = path
        self.created = created
        self.size = 0
        self._tar = tar
        self._directories: dict[str, bool] = {}

    def add_document(self, name: str, content: str) -> None:
        entry = tarfile.TarInfo(name)
        # Shell commands can hold names that aren't UTF-8.
        encoded = content.encode(errors="surrogateescape")
        entry.size = len(encoded)
        entry.mtime = int(self.created.timestamp())
        self._add(entry, io.BytesIO(encoded))

    def add_directory(self, source: Path, name: str) -> bool:
        """Add a directory's own entry once. False if there is no such directory."""
        if name not in self._directories:
            try:
                info = os.lstat(source)
            except OSError:
                info = None
            exists = info is not None and stat.S_ISDIR(info.st_mode)
            if exists:
                entry = _entry(name, info)
                entry.type = tarfile.DIRTYPE
                # Without these, nothing could be unpacked into it or deleted from it.
                entry.mode |= stat.S_IRWXU
                self._add(entry)
            self._directories[name] = exists
        return self._directories[name]

    def copy(self, root: Path, path: str, into: str) -> CopyResult:
        """Copy a file or symlink, with the directories above it.

        `path` is relative to `root`, and `into` is the directory in the Archive that
        stands for `root`.
        """
        directories = [path[:i] for i, letter in enumerate(path) if letter == "/"]
        directories_exist = all(
            self.add_directory(root / directory, f"{into}/{directory}")
            for directory in directories
        )
        source = os.path.join(root, path)
        name = f"{into}/{path}"
        try:
            info = os.lstat(source)
            if not directories_exist:
                # One is a symlink now, and may lead out of the Project.
                message = "isn't saved, because a directory above it was replaced"
                return CopyResult(None, Notice(CHANGED, path, message))
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(source)
            else:
                descriptor = _open(source)
        except (FileNotFoundError, NotADirectoryError):
            return CopyResult(None, _vanished(path))
        except OSError as exc:
            return CopyResult(
                None, Notice(UNREADABLE, path, f"can't be read: {exc.strerror}")
            )
        if stat.S_ISLNK(info.st_mode):
            entry = _entry(name, info)
            entry.type = tarfile.SYMTYPE
            entry.linkname = target
            self._add(entry)
            return CopyResult(SavedFile(len(os.fsencode(target)), target=target))
        with open(descriptor, "rb") as file:
            return self._copy_content(file, source, path, name)

    def _copy_content(
        self, file: BinaryIO, source: str, path: str, name: str
    ) -> CopyResult:
        before = os.fstat(file.fileno())
        if not stat.S_ISREG(before.st_mode):
            message = (
                "isn't saved, because it was replaced by something other than a file"
            )
            return CopyResult(None, Notice(CHANGED, path, message))
        entry = _entry(name, before)
        entry.size = before.st_size
        content = _Content(file, before.st_size)
        self._add(entry, content)
        saved = SavedFile(before.st_size, content.checksum.hexdigest())
        if content.error is not None:
            message = (
                "ends with zeros in the Archive, because it can't be read to its end: "
                f"{content.error.strerror}"
            )
            return CopyResult(saved, Notice(UNREADABLE, path, message))
        if content.missing:
            message = (
                "ends with zeros in the Archive, because it became shorter while it "
                "was read"
            )
            return CopyResult(saved, Notice(CHANGED, path, message))
        if _has_changed(before, file, source):
            message = (
                "may mix old and new content in the Archive, because it changed while "
                "it was read"
            )
            return CopyResult(saved, Notice(CHANGED, path, message))
        return CopyResult(saved)

    def _add(self, entry: tarfile.TarInfo, content: object = None) -> None:
        self._tar.addfile(entry, content)
        # tarfile keeps every entry, to answer questions that aren't asked here.
        self._tar.members.clear()


class _Content:
    """Exactly `size` bytes of a file for tarfile, with a checksum of them.

    The size has been written already, so zeros take the place of what is missing.
    """

    def __init__(self, file: BinaryIO, size: int) -> None:
        self.checksum = hashlib.sha256()
        self.missing = 0
        self.error: OSError | None = None
        self._file = file
        self._left = size

    def read(self, size: int) -> bytes:
        size = min(size, self._left)
        content = b""
        if not self.missing:
            try:
                content = self._file.read(size)
            except OSError as exc:
                self.error = exc
        if len(content) < size:
            self.missing += size - len(content)
            content = content.ljust(size, b"\0")
        self._left -= size
        self.checksum.update(content)
        return content


def _open(path: str) -> int:
    # Something else may have taken the place of the file, such as a pipe, which would
    # block, or a symlink.
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)


def _has_changed(before: os.stat_result, file: BinaryIO, source: str) -> bool:
    found = [os.fstat(file.fileno())]
    try:
        found.append(os.lstat(source))
    except OSError:
        pass  # Deleted since, but it was read to the end.
    return any(
        (info.st_ino, info.st_size, info.st_mtime_ns)
        != (before.st_ino, before.st_size, before.st_mtime_ns)
        for info in found
    )


def _vanished(path: str) -> Notice:
    return Notice(VANISHED, path, "was deleted before it could be saved")


def _entry(name: str, info: os.stat_result) -> tarfile.TarInfo:
    """An entry with a file's mode and modification time, and without its owner."""
    entry = tarfile.TarInfo(name)
    entry.mode = stat.S_IMODE(info.st_mode)
    seconds, fraction = divmod(info.st_mtime_ns, 10**9)
    entry.mtime = seconds
    if fraction:
        # tarfile would write a float, which can't hold nanoseconds.
        entry.pax_headers["mtime"] = f"{Decimal(info.st_mtime_ns).scaleb(-9):f}"
    return entry


class _Sink:
    """Passes content on until something fails, and drops the rest.

    gzip writes its last bytes even after an error, which could wait forever for a
    Target that has stopped responding.
    """

    def __init__(self, stream: BinaryIO) -> None:
        self._stream: BinaryIO | None = stream

    @contextmanager
    def stopping_at_errors(self) -> Iterator[None]:
        try:
            yield
        except BaseException:
            self._stream = None
            raise

    def write(self, content: bytes) -> int:
        if self._stream is not None:
            with self.stopping_at_errors():
                self._stream.write(content)
        return len(content)

    def flush(self) -> None:
        if self._stream is not None:
            self._stream.flush()


@contextmanager
def writing_archive(
    folder: Path,
    name: ArchiveName,
    public_key: str | None,
    *,
    run: ExclusiveRun,
    before_finishing: Callable[[], None],
) -> Iterator[ArchiveWriter]:
    """Write a new Archive into a Repo Folder, which is created if needed.

    If the context ends with an error, nothing is left of the Archive. Raises OSError
    and EncryptionError. Without a public key the Archive isn't encrypted.
    `before_finishing` is called when only the final name is missing.
    """
    folder.mkdir(parents=True, exist_ok=True)
    path, partial, output, created = _reserve(folder, name, run)
    unfinished = partial
    try:
        with output:
            stream = (
                nullcontext(output)
                if public_key is None
                else encryption.encrypting(output, public_key)
            )
            with (
                stream as encrypted,
                nullcontext(_Sink(encrypted)) as sink,
                gzip.GzipFile(
                    filename="", mode="wb", fileobj=sink, mtime=0,
                    compresslevel=_COMPRESSION_LEVEL,
                ) as compressed,
                tarfile.open(
                    fileobj=compressed, mode="w|", format=tarfile.PAX_FORMAT,
                    copybufsize=_BLOCK_SIZE,
                ) as tar,
            ):  # fmt: skip
                writer = ArchiveWriter(tar, path, created)
                with sink.stopping_at_errors():
                    yield writer
            output.flush()
            os.fsync(output.fileno())
            writer.size = os.fstat(output.fileno()).st_size
        _write_instructions(folder)
        before_finishing()
        os.rename(partial, path)
        unfinished = path
        _sync_directory(folder)
    except BaseException:
        with suppress(OSError):  # The Target may be gone. `run` knows about the file.
            unfinished.unlink(missing_ok=True)
        raise


def _sync_directory(path: Path) -> None:
    """Make a new name in a directory last, where the file system can do that."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    except OSError as exc:
        if exc.errno not in _NOT_SUPPORTED:
            raise
    finally:
        os.close(descriptor)


def _reserve(
    folder: Path, name: ArchiveName, run: ExclusiveRun
) -> tuple[Path, Path, BinaryIO, datetime]:
    """Choose a name that isn't taken, and create the temporary file for it."""
    while True:
        created = datetime.now(UTC).replace(microsecond=0)
        path = folder / name.at(created)
        partial = path.with_name(path.name + _PARTIAL_SUFFIX)
        run.add_unfinished(partial)
        try:
            # Another run that wants the same name fails here, or finds it taken below.
            descriptor = os.open(partial, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            run.forget_unfinished(partial)
        else:
            if not os.path.lexists(path):
                return path, partial, open(descriptor, "w+b"), created
            os.close(descriptor)
            partial.unlink()
        time.sleep(0.1)


INSTRUCTIONS_NAME = "HOW-TO-RESTORE.txt"
_INSTRUCTIONS = f"""\
These files are backups made by private-sync. Each one is complete in itself, up to the
Layer in its name.

A file that ends in .tar.gz{encryption.SUFFIX} is encrypted. To open one you need
the file with your private key, `tar`, and
{encryption.REQUIREMENT}. Some Linux
distributions have an older version, which can't open it.

    mkdir unpacked
    {encryption.DECRYPT_COMMAND} | tar -xzpf - -C unpacked

If the first command prints an error, the file is damaged or incomplete, and so is what
was unpacked.

A file that ends in .tar.gz isn't encrypted, and needs only `tar`:

    mkdir unpacked
    tar -xzpf ARCHIVE -C unpacked

Then read RESTORE.md in the new directory.

A file that ends in {_PARTIAL_SUFFIX} is from a run that hasn't finished or was
interrupted. It can't be used.
"""


def _write_instructions(folder: Path) -> None:
    path = folder / INSTRUCTIONS_NAME
    content = _INSTRUCTIONS.encode()
    if not path.is_file() or path.read_bytes() != content:
        path.write_bytes(content)
