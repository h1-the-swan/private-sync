"""Look into Ignored directories, whose files a scan doesn't list."""

from __future__ import annotations

import os
import stat
from bisect import bisect_left
from collections import deque
from collections.abc import Collection, Iterator

from private_sync.checkout import CheckoutScan


def walk_ignored(
    scan: CheckoutScan, ignored_path: str, separate_directories: Collection[str]
) -> Iterator[tuple[str, os.stat_result | None]]:
    """What is at an Ignored path and below it, except files that the scan lists.

    Yields paths relative to the Checkout, with None for what can't be read. A directory
    comes before its entries, those before anything deeper, and names are in order. A
    `.git` is yielded and not entered. `separate_directories` are absolute paths that
    aren't part of a Checkout around them, and are left out. So are nested repositories,
    where the scan has looked at everything.
    """
    nested = {place.path for place in scan.nested}
    to_visit = deque([ignored_path.removesuffix("/")])
    while to_visit:
        path = to_visit.popleft()
        absolute = os.path.join(scan.root, path)
        if path in nested or absolute in separate_directories or _is_listed(scan, path):
            continue
        try:
            info = os.lstat(absolute)
            is_entered = stat.S_ISDIR(info.st_mode) and os.path.basename(path) != ".git"
            names = sorted(os.listdir(absolute)) if is_entered else []
        except FileNotFoundError:
            continue
        except OSError:
            yield path, None
            continue
        yield path, info
        to_visit += [f"{path}/{name}" for name in names]


def _is_listed(scan: CheckoutScan, path: str) -> bool:
    index = bisect_left(scan.files, path, key=lambda file: file.path)
    return index < len(scan.files) and scan.files[index].path == path
