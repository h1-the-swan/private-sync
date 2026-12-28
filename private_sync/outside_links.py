"""Find the symlinks that lead outside the Project, where nothing is saved."""

from __future__ import annotations

import os
import stat
from collections import defaultdict
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from private_sync.checkout import CheckoutScan
from private_sync.layers import LAYERS, Layer, layers_through
from private_sync.plan import Plan

# As many as Linux follows for one path.
_MAX_FOLLOWED = 40


@dataclass(frozen=True)
class OutsideLink:
    """A symlink at `path` in a Checkout, and the absolute path that it leads to."""

    scan: CheckoutScan
    path: str
    leads_to: str


@dataclass(frozen=True)
class LinkedPlace:
    """What several symlinks lead to, or the directory that has all of it."""

    path: str
    links: list[OutsideLink]

    def checkouts_by_path(self) -> dict[str, list[CheckoutScan]]:
        """The symlinks by path, as several Checkouts tend to have the same one."""
        found: dict[str, list[CheckoutScan]] = {}
        for link in self.links:
            found.setdefault(link.path, []).append(link.scan)
        return found


def find_outside_links(plan: Plan, cut_off: Layer = LAYERS[-1]) -> list[LinkedPlace]:
    """The symlinks up to a Cut-off that lead outside, by place. Those with the most
    symlinks come first."""
    layers = {layer.name for layer in layers_through(cut_off)}
    named = [*plan.project.named, Path(os.path.expanduser("~"))]
    project = _Project(_directories(plan), _links_on_the_way(named))
    links = []
    for scan in plan.checkouts:
        for file in scan.files:
            if stat.S_ISLNK(file.mode) and file.assignment.layer in layers:
                place = project.leads_outside(os.path.join(scan.root, file.path))
                if place is not None:
                    links.append(OutsideLink(scan, file.path, place))
    return _by_place(links)


def _directories(plan: Plan) -> list[Path]:
    """Every directory that is a part of the Project, wherever it is.

    One of a missing Checkout is too, because that is reported as a problem.
    """
    missing = [item.path for item in plan.project.missing if item.path is not None]
    of_nested = [nested.project.git_directory for nested in plan.nested]
    return [
        *plan.project.separate_directories,
        *missing,
        *(directory for directory in of_nested if directory is not None),
    ]


def _links_on_the_way(paths: Iterable[Path]) -> dict[str, str]:
    """The symlinks on paths that are in use anyway, with where they lead.

    Someone who works in a Project through a symlink also has links with such a path.
    """
    found: dict[str, str] = {}
    for path in paths:
        place = "/"
        for name in path.parts[1:]:
            place = os.path.normpath(os.path.join(place, name))
            if os.path.islink(place):
                found[place] = os.path.realpath(place)
                place = found[place]
    return found


class _Project:
    """Tells what is inside the Project, and follows links as long as they are.

    `known` are links outside whose targets are known.
    """

    def __init__(self, directories: Iterable[Path], known: Mapping[str, str]) -> None:
        self._directories = set(map(str, directories))
        self._targets: dict[str, str | None] = dict(known)

    def _has(self, path: str) -> bool:
        while path not in self._directories:
            above = os.path.dirname(path)
            if above == path:
                return False
            path = above
        return True

    def leads_outside(self, link: str) -> str | None:
        """The place outside that a symlink in the Project leads to, if it does.

        Nothing outside is looked at, not even whether it exists, because it may be on a
        drive that is slow or no longer responds.
        """
        place, to_go = os.path.dirname(link), [os.path.basename(link)]
        followed = 0
        while to_go:
            name = to_go.pop()
            if name in ("", "."):
                continue
            if name == "..":
                place = os.path.dirname(place)
                continue
            place = os.path.join(place, name)
            target = self._target(place)
            if target is None:
                continue
            followed += 1
            if followed > _MAX_FOLLOWED:
                return None  # A loop, which leads nowhere.
            place = "/" if target.startswith("/") else os.path.dirname(place)
            to_go += reversed(target.split("/"))
        return None if self._has(place) else place

    def _target(self, path: str) -> str | None:
        """What a symlink says. None for anything else, and for what can't be read or
        is outside."""
        if path not in self._targets:
            self._targets[path] = None
            if self._has(path):
                with suppress(OSError):
                    self._targets[path] = os.readlink(path)
        return self._targets[path]


def _by_place(links: list[OutsideLink]) -> list[LinkedPlace]:
    """Group by what the symlinks lead to, or by its directory if they lead to several
    things there."""
    neighbours: defaultdict[str, set[str]] = defaultdict(set)
    for link in links:
        neighbours[os.path.dirname(link.leads_to)].add(link.leads_to)
    groups: dict[str, list[OutsideLink]] = {}
    for link in links:
        place, above = link.leads_to, os.path.dirname(link.leads_to)
        # That two things are both below "/" says nothing about them.
        if len(neighbours[above]) > 1 and above != "/":
            place = above
        groups.setdefault(place, []).append(link)
    for group in groups.values():
        group.sort(key=lambda link: (link.path, link.scan.worktree or ""))
    return sorted(
        (LinkedPlace(place, group) for place, group in groups.items()),
        key=lambda place: (-len(place.links), place.path),
    )
