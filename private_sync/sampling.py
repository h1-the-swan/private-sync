"""Look into files, to estimate their compressed size and to recognise databases."""

from __future__ import annotations

import errno
import os
import stat
import zlib
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

_SQLITE_SIGNATURE = b"SQLite format 3\0"

# Files up to this size are compressed whole.
_WHOLE_FILE_LIMIT = 256 * 1024
_SAMPLE_SIZE = 16 * 1024
_MIN_SAMPLES = 16
_MAX_SAMPLES = 64
_FILE_SIZE_PER_EXTRA_SAMPLE = 16 * 1024 * 1024
# How far back a compressor looks for repetitions.
_WINDOW = 32 * 1024

# zlib lets other threads run while it compresses, but the samples are small, so more
# threads than this only wait for each other.
_THREADS = 4
_FILES_PER_TASK = 32


@dataclass(frozen=True, slots=True)
class Sample:
    """What reading parts of a file shows. `compressed_size` is an estimate in bytes."""

    compressed_size: int
    is_sqlite: bool = False


def sample_files(files: Sequence[tuple[str, int]]) -> list[Sample]:
    """Sample files, given as paths with their sizes. The result has the same order.

    A sample depends only on the size and content of its file. Each thread holds no more
    than `_WHOLE_FILE_LIMIT` bytes of content at a time.
    """
    tasks = [
        files[start : start + _FILES_PER_TASK]
        for start in range(0, len(files), _FILES_PER_TASK)
    ]
    with ThreadPoolExecutor(_THREADS) as pool:
        return [
            sample for samples in pool.map(_sample_all, tasks) for sample in samples
        ]


def _sample_all(files: Sequence[tuple[str, int]]) -> list[Sample]:
    return [_sample(path, size) for path, size in files]


def _sample(path: str, size: int) -> Sample:
    """Sample one file. A symlink is stored as a link and takes no space here.

    A file that can't be read, or has vanished, counts in full.
    """
    try:
        # O_NONBLOCK matters if a pipe has just taken the file's place.
        file = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        return Sample(0 if exc.errno == errno.ELOOP else size)
    try:
        if not size or not stat.S_ISREG(os.fstat(file).st_mode):
            return Sample(0)
        start = os.pread(file, len(_SQLITE_SIGNATURE), 0)
        return Sample(_compressed_size(file, size), start == _SQLITE_SIGNATURE)
    except OSError:
        return Sample(size)
    finally:
        os.close(file)


def _compressed_size(file: int, size: int) -> int:
    if size <= _WHOLE_FILE_LIMIT:
        offsets, length = [0], size
    else:
        extra = size // _FILE_SIZE_PER_EXTRA_SAMPLE
        count = min(_MIN_SAMPLES + extra, _MAX_SAMPLES)
        length = _SAMPLE_SIZE
        # Each sample is in the middle of an equal share of the file.
        offsets = [(size - length) * (2 * i + 1) // (2 * count) for i in range(count)]
    read = compressed = 0
    for offset in offsets:
        # What comes before a sample helps to compress it, as in the whole file.
        start = max(0, offset - _WINDOW)
        content = os.pread(file, offset - start + length, start)
        before, sample = content[: offset - start], content[offset - start :]
        compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS, zdict=before)
        compressed += len(compressor.compress(sample)) + len(compressor.flush())
        read += len(sample)
    # Nothing is read if the file has just been truncated.
    return round(compressed / read * size) if read else size


def is_sqlite_file(path: str) -> bool:
    """Whether a regular file starts like a SQLite database. It isn't opened as one."""
    try:
        file = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        return os.pread(file, len(_SQLITE_SIGNATURE), 0) == _SQLITE_SIGNATURE
    except OSError:
        return False
    finally:
        os.close(file)
