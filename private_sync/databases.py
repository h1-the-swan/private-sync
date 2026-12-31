"""Find SQLite databases that a Cut-off leaves out."""

from __future__ import annotations

import os
import stat
from collections.abc import Collection
from dataclasses import dataclass, field

from private_sync.checkout import CheckoutScan, IgnoredPath
from private_sync.contents import CheckoutContents, Content
from private_sync.ignored_content import walk_ignored
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.plan import Plan
from private_sync.sampling import Sample, is_sqlite_file

SQLITE_LEFT_OUT = "sqlite-left-out"

# How many entries of an Ignored directory are looked at, nearest to its top first.
SEARCH_LIMIT = 1000

# SQLite writes whole pages, which are at least this many bytes.
_SMALLEST_PAGE = 512


@dataclass
class Database:
    """A SQLite file in one Layer, or Ignored if `layer` is None.

    `sizes` has an entry in bytes for each Checkout that has it.
    """

    path: str
    layer: str | None
    sizes: list[tuple[CheckoutScan, int]] = field(default_factory=list)

    @property
    def size(self) -> int:
        return sum(size for _, size in self.sizes)

    @property
    def left_out_by(self) -> tuple[Layer, ...]:
        """The Cut-offs that don't include it."""
        names = [layer.name for layer in LAYERS]
        return LAYERS if self.layer is None else LAYERS[: names.index(self.layer)]


@dataclass
class Databases:
    """What a search found. Each is left out by at least one Cut-off.

    They are in the order of their Layers, with the Ignored ones last, and then by size.
    `partly_searched` holds the Ignored directories with more than `SEARCH_LIMIT`
    entries.
    """

    found: list[Database]
    partly_searched: list[tuple[CheckoutScan, IgnoredPath]]

    def by_layer(self) -> dict[str | None, list[Database]]:
        """The same ones, with None for those that are Ignored."""
        groups: dict[str | None, list[Database]] = {}
        for database in self.found:
            groups.setdefault(database.layer, []).append(database)
        return groups


def find_databases(
    checkouts: list[CheckoutContents], separate_directories: Collection[str]
) -> Databases:
    """Look for files with the signature of SQLite, without opening them as databases.

    `separate_directories` is as for `walk_ignored`.
    """
    found: dict[tuple[str, str | None], Database] = {}
    partly_searched: list[tuple[CheckoutScan, IgnoredPath]] = []

    def add(scan: CheckoutScan, path: str, layer: str | None, size: int) -> None:
        database = found.setdefault((path, layer), Database(path, layer))
        database.sizes.append((scan, size))

    for checkout in checkouts:
        scan = checkout.scan
        for content in checkout.contents:
            if content.sample.is_sqlite and content.layer != LAYERS[0].name:
                add(scan, content.path, content.layer, content.size)
        for file in scan.files:
            if file.assignment.layer == HISTORY.name:
                if _is_database(scan, file.path, file.facts.size):
                    add(scan, file.path, HISTORY.name, file.facts.size)
        for ignored in scan.ignored:
            entries = walk_ignored(scan, ignored.path, separate_directories)
            for number, (path, info) in enumerate(entries):
                if number > SEARCH_LIMIT:  # The first entry is the directory itself.
                    partly_searched.append((scan, ignored))
                    break
                if info is not None and stat.S_ISREG(info.st_mode):
                    if _is_database(scan, path, info.st_size):
                        add(scan, path, None, info.st_size)

    databases = sorted(
        found.values(),
        key=lambda database: (len(database.left_out_by), -database.size, database.path),
    )
    return Databases(databases, partly_searched)


def databases_left_out(plan: Plan, cut_off: Layer) -> Databases:
    """What `find_databases` finds outside the Layers up to a Cut-off.

    Reads only the first bytes of files that a backup leaves out.
    """
    later = {layer.name for layer in LAYERS[LAYERS.index(cut_off) + 1 :]}
    contents = [
        CheckoutContents(
            scan,
            [
                Content(file, Sample(0, _is_database(scan, file.path, file.facts.size)))
                for file in scan.files
                if file.assignment.layer in later - {HISTORY.name}
            ],
        )
        for scan in plan.checkouts
    ]
    separate = {str(path) for path in plan.project.separate_directories}
    databases = find_databases(contents, separate)
    databases.found = [
        database for database in databases.found if cut_off in database.left_out_by
    ]
    return databases


def _is_database(scan: CheckoutScan, path: str, size: int) -> bool:
    if not size or size % _SMALLEST_PAGE:
        return False
    return is_sqlite_file(os.path.join(scan.root, path))
