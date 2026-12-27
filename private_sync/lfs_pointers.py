"""Read Git LFS pointers, which git has in place of the content of a file.

A pointer names the SHA-256 and the size of the content, so none of this needs Git LFS.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from private_sync.blob_contents import read_blobs
from private_sync.git_status import IndexEntry, run_git

_POINTER = re.compile(
    rb"version https?://[^\n]+\n(?:ext-[^\n]+\n)*"
    rb"oid sha256:([0-9a-f]{64})\nsize (\d{1,18})\n"
)
# Git LFS takes nothing longer for a pointer, and nothing shorter matches the above.
SIZE_LIMIT = 1024
_MIN_SIZE = 90


@dataclass(frozen=True, slots=True)
class Pointer:
    """What a pointer says about the content. `name` is its SHA-256."""

    name: str
    size: int


def pointers_of(repository: Path, blobs: Collection[str]) -> dict[str, Pointer]:
    """The pointers among some objects, by object id. Raises GitError."""
    if not blobs:
        return {}
    answers = run_git(
        repository,
        "--no-replace-objects",
        "cat-file",
        "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        stdin="".join(f"{name}\n" for name in sorted(blobs)).encode(),
    )
    sizes = {}
    for line in answers.splitlines():
        name, kind, *size = line.split(" ")
        if kind == "blob" and _MIN_SIZE <= int(size[0]) < SIZE_LIMIT:
            sizes[name] = int(size[0])
    return {
        name: Pointer(match[1].decode(), int(match[2]))
        for name, content in read_blobs(repository, sizes)
        if (match := _POINTER.fullmatch(content))
    }


def has_content_of(root: Path, entry: IndexEntry, pointer: Pointer) -> bool:
    """Whether the file of an index entry is there as git has it on record."""
    try:
        with open(root / entry.path, "rb") as file:
            info = os.fstat(file.fileno())
            is_executable = bool(info.st_mode & stat.S_IXUSR)
            if info.st_size != pointer.size or is_executable != (
                entry.mode == "100755"
            ):
                return False
            return hashlib.file_digest(file, "sha256").hexdigest() == pointer.name
    except OSError:
        return False
