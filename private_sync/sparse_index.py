"""Expand a git index that has whole directories as entries.

git makes such an index for a sparse checkout. When it has to expand one, it writes tree
objects into the repository, or sets the time of those that are there. So git gets a
copy of the index that is already whole. gitformat-index(5) describes the format.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Callable, Iterable, Iterator

# The extension that such an index has.
_MARK = b"sdir"
_HEADER = struct.Struct(">4sII")
# Two times, device, inode, mode, user, group and size.
_MODE = struct.Struct(">24xI12x")
_FLAGS = struct.Struct(">H")
_DIRECTORY = 0o040000
_EXTENDED = 0x4000
_LONGEST_NAME = 0x0FFF
# One of the extended flags.
_SKIP_WORKTREE = _FLAGS.pack(0x4000)

# The mode, object id and path of each file in a tree, in git's order.
TreeEntry = tuple[int, bytes, bytes]


def may_be_sparse(index: bytes) -> bool:
    """Whether an index may have directories as entries. A path can hold the same text,
    and then expanding it changes nothing of importance."""
    return _MARK in index


def expand(
    index: bytes, id_size: int, read_tree: Callable[[str], Iterable[TreeEntry]]
) -> bytes:
    """The same index with an entry for each file, as git would expand it in memory.

    Entries keep what they say about the file on disk, so git needs to read no more
    files than with the original. `id_size` is the length of an object id in bytes, and
    `read_tree` lists what is below the tree with an id. Raises ValueError if this isn't
    an index in a known format.
    """
    entries: list[bytes] = []
    try:
        for start, extended, path in _entries(index, id_size):
            (mode,) = _MODE.unpack_from(start)
            if mode != _DIRECTORY:
                entries.append(_padded(start + extended, path))
                continue
            tree = start[_MODE.size : _MODE.size + id_size].hex()
            for file_mode, object_id, name in read_tree(tree):
                full = path + name
                flags = _EXTENDED | min(len(full), _LONGEST_NAME)
                new = _MODE.pack(file_mode) + object_id + _FLAGS.pack(flags)
                entries.append(_padded(new + _SKIP_WORKTREE, full))
    except (struct.error, IndexError) as exc:
        raise ValueError("it ends too early") from exc
    content = _HEADER.pack(b"DIRC", 3, len(entries)) + b"".join(entries)
    algorithm = hashlib.sha1 if id_size == 20 else hashlib.sha256
    return content + algorithm(content).digest()


def _entries(index: bytes, id_size: int) -> Iterator[tuple[bytes, bytes, bytes]]:
    """What comes before the path of each entry, its extended flags, and the path."""
    signature, version, number = _HEADER.unpack_from(index)
    if signature != b"DIRC" or version not in (2, 3, 4):
        raise ValueError("it has an unknown format")
    place, path = _HEADER.size, b""
    fixed = _MODE.size + id_size + _FLAGS.size
    for _ in range(number):
        begin, place = place, place + fixed
        start = index[begin:place]
        (flags,) = _FLAGS.unpack_from(index, place - _FLAGS.size)
        extended = b""
        if flags & _EXTENDED:
            extended = index[place : place + _FLAGS.size]
            place += _FLAGS.size
        kept = b""
        if version == 4:  # A path leaves out what it shares with the one before.
            removed, place = _read_number(index, place)
            kept = path[: len(path) - removed]
        end = index.find(b"\0", place)
        if end < 0:
            raise ValueError("it ends too early")
        path = kept + index[place:end]
        place = end + 1
        if version != 4:
            place = begin + _padded_size(end - begin)
        yield start, extended, path


def _read_number(index: bytes, place: int) -> tuple[int, int]:
    """A number of variable length, as in a pack, and the place after it."""
    byte = index[place]
    value = byte & 0x7F
    while byte & 0x80:
        place += 1
        byte = index[place]
        value = ((value + 1) << 7) | (byte & 0x7F)
    return value, place + 1


def _padded_size(size: int) -> int:
    """At least one NUL follows a path, up to a multiple of 8 bytes for the entry."""
    return (size + 8) & ~7


def _padded(start: bytes, path: bytes) -> bytes:
    entry = start + path
    return entry.ljust(_padded_size(len(entry)), b"\0")
