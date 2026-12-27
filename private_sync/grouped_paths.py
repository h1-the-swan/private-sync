"""Shorten a long list of paths by naming directories in place of their files."""

from __future__ import annotations

import heapq
from collections.abc import Iterable


def group_paths(paths: Iterable[str], limit: int) -> dict[str, list[str]]:
    """Map each path to itself, or a directory to all of the paths in it.

    The names of directories end in "/". Those with few entries are opened first, for as
    long as the result has at most `limit` items. It is in the order of the names.
    """
    tree: dict[str, set[str]] = {"": set()}
    members: dict[str, list[str]] = {"": []}
    for path in sorted(set(paths)):
        name = path
        while name:
            members.setdefault(name, []).append(path)
            above = name.rstrip("/").rpartition("/")[0]
            above = f"{above}/" if above else ""
            tree.setdefault(above, set()).add(name)
            name = above
        members[""].append(path)
    shown = {""}
    closed = [(len(tree[""]), "")]
    while closed:
        size, directory = heapq.heappop(closed)
        # The first directory in the Archive says nothing, so it is always opened.
        if directory and len(shown) - 1 + size > limit:
            break
        shown.remove(directory)
        shown |= tree[directory]
        for name in tree[directory]:
            if name in tree:
                heapq.heappush(closed, (len(tree[name]), name))
    return {name: members[name] for name in sorted(shown)}
