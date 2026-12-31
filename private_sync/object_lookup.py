"""Ask git which objects some names stand for."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

from private_sync.git_status import run_git

# In the files that git writes. A number that is longer or shorter isn't an id.
OBJECT_IDS = re.compile(rb"\b(?:[0-9a-f]{64}|[0-9a-f]{40})\b")


class GitObject(NamedTuple):
    """`kind` is "blob", "commit", "tag" or "tree", and `size` is in bytes."""

    name: str
    kind: str
    size: int


def look_up(
    repository: Path,
    names: Iterable[str],
    *,
    isolated: bool = False,
    follow_replacements: bool = True,
    settings: Mapping[str, str] | None = None,
) -> list[GitObject | None]:
    """The object of each name, in the same order, and None for one that git can't find.

    A name can be a shortened id, or anything else that git understands in one word.
    `follow_replacements` stands for looking at replacement refs. Raises GitError.
    """
    lines = "".join(f"{name}\n" for name in names)
    if not lines:
        return []
    answers = run_git(
        repository,
        *([] if follow_replacements else ["--no-replace-objects"]),
        "cat-file",
        "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        stdin=lines.encode(),
        isolated=isolated,
        settings=settings or {},
    )
    # For one that it can't find, git prints the name and "missing" or "ambiguous".
    fields = (line.split(" ") for line in answers.splitlines())
    return [
        GitObject(found[0], found[1], int(found[2])) if len(found) == 3 else None
        for found in fields
    ]


def blob_sizes(
    repository: Path,
    names: Iterable[str],
    *,
    isolated: bool = False,
    follow_replacements: bool = True,
) -> dict[str, int]:
    """The sizes of the blobs among some objects, by object id. Raises GitError."""
    found = look_up(
        repository,
        names,
        isolated=isolated,
        follow_replacements=follow_replacements,
    )
    return {item.name: item.size for item in found if item and item.kind == "blob"}
