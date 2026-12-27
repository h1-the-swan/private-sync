"""Read the content of many blobs, and compare it with that of files."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator, Mapping
from pathlib import Path

from private_sync.git_status import GitError, run_git

# How much content to hold in memory at once.
_BATCH_BYTES = 32 * 1024 * 1024


def blob_checksums(
    repository: Path, wanted: Mapping[str, set[int]], *, isolated: bool = False
) -> dict[str, tuple[int, str]]:
    """The size and SHA-256 of blobs that have one of the sizes given for each.

    `wanted` is by object id. A blob is left out if it has another size, so that its
    content is only read when it can be the same as that of a file. If git can't read
    one, as in a partial clone, the result is empty.
    """
    if not wanted:
        return {}
    names = "".join(f"{name}\n" for name in wanted)
    try:
        answers = run_git(
            repository,
            "cat-file",
            "--batch-check=%(objectname) %(objecttype) %(objectsize)",
            stdin=names.encode(),
            isolated=isolated,
        )
        sizes = {}
        for line in answers.splitlines():
            name, kind, *size = line.split(" ")
            if kind == "blob" and int(size[0]) in wanted[name]:
                sizes[name] = int(size[0])
        return {
            name: (len(content), hashlib.sha256(content).hexdigest())
            for name, content in read_blobs(repository, sizes, isolated=isolated)
        }
    except GitError:
        return {}


def read_blobs(
    repository: Path, sizes: Mapping[str, int], *, isolated: bool = False
) -> Iterator[tuple[str, bytes]]:
    """The object id and content of each blob, a part of them at a time.

    `sizes` has their sizes, by object id. Raises GitError, also in a partial clone that
    lacks one of them.
    """
    for batch in in_batches(sizes):
        yield from _contents(repository, batch, isolated)


def in_batches(sizes: Mapping[str, int]) -> Iterator[list[str]]:
    """The names of some content in groups that are small enough to hold in memory."""
    batch: list[str] = []
    total = 0
    for name, size in sizes.items():
        if batch and total + size > _BATCH_BYTES:
            yield batch
            batch, total = [], 0
        batch.append(name)
        total += size
    if batch:
        yield batch


def _contents(
    repository: Path, names: list[str], isolated: bool
) -> Iterator[tuple[str, bytes]]:
    output = os.fsencode(
        run_git(
            repository,
            "cat-file",
            "--batch=%(objectname) %(objectsize)",
            stdin="".join(f"{name}\n" for name in names).encode(),
            isolated=isolated,
        )
    )
    start = 0
    while start < len(output):
        end = output.index(b"\n", start)
        name, size = output[start:end].decode().split(" ")
        start = end + 1 + int(size)
        yield name, output[end + 1 : start]
        start += 1  # A newline follows the content.
