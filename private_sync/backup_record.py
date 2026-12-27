"""What one run saved, for the documents in the Archive and the report about it."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from private_sync.archive import CopyResult, SavedFile
from private_sync.checkout import CheckoutScan, Notice, ScannedFile
from private_sync.databases import Databases
from private_sync.git_directory_copy import GitDirectoryCopy
from private_sync.git_history import GitRecord
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.old_archives import OldArchives
from private_sync.plan import Plan
from private_sync.saved_state import BUNDLE

MANIFEST = "manifest.json"
NOT_INCLUDED = "NOT-INCLUDED.md"
RESTORE = "RESTORE.md"


def checkout_directory(worktree: str | None) -> str:
    """The directory in an Archive that stands for a Checkout, from git's name."""
    return "main" if worktree is None else f"worktrees/{worktree}"


@dataclass(frozen=True, slots=True)
class BackedUpFile:
    """A file that a run tried to save. `directory` is that of its Checkout."""

    directory: str
    scanned: ScannedFile
    result: CopyResult


@dataclass
class Backup:
    """One Archive. Its lists fill up while it is written.

    `git` is None for a plain directory, and if git failed. `git_copy` is the copy of
    the git directory that takes the place of the history then. `git_files` is what else
    the Archive holds of git, by path in the Archive, and is empty if the Cut-off leaves
    the history out. `problems` and `notes` are about single Checkouts and their files,
    and come in addition to those of the Project in `plan`.
    `databases` are those that the Archive doesn't have, and `size` is that of the
    Archive. `old_archives` is None unless the Target has a number to keep and this
    Archive has no problems.
    """

    plan: Plan
    cut_off: Layer
    machine: str
    include_worktrees: bool
    path: Path
    created: datetime
    databases: Databases
    git: GitRecord | None = None
    git_copy: GitDirectoryCopy | None = None
    git_files: dict[str, SavedFile] = field(default_factory=dict)
    size: int = 0
    old_archives: OldArchives | None = None
    files: list[BackedUpFile] = field(default_factory=list)
    problems: list[tuple[CheckoutScan, Notice]] = field(default_factory=list)
    notes: list[tuple[CheckoutScan, Notice]] = field(default_factory=list)

    @property
    def layers(self) -> tuple[Layer, ...]:
        return layers_through(self.cut_off)

    @property
    def layers_left_out(self) -> tuple[Layer, ...]:
        return LAYERS[len(self.layers) :]

    @property
    def content_size(self) -> int:
        """The bytes of the content before compression, as `--max-size` counts them."""
        files = files_size(self.plan, self.cut_off)
        of_git = dict(self.git_files)
        if self.git_copy is not None:
            of_git |= self.git_copy.files
        return files + sum(file.size for file in of_git.values())

    @property
    def bundle(self) -> SavedFile | None:
        """The history. None if the Cut-off leaves it out, or there are no commits."""
        return self.git_files.get(BUNDLE)

    @property
    def includes_history(self) -> bool:
        return HISTORY in self.layers

    @property
    def has_problems(self) -> bool:
        return bool(self.plan.problems or self.problems)

    def files_to_copy(self, scan: CheckoutScan) -> Iterator[ScannedFile]:
        """The files of a Checkout that need a copy, as the history has the others."""
        names = {layer.name for layer in self.layers} - {HISTORY.name}
        return (file for file in scan.files if file.assignment.layer in names)


def files_size(plan: Plan, cut_off: Layer) -> int:
    """The bytes of all files that are copied one by one."""
    layers = layers_through(cut_off)
    return sum(
        total.size
        for total in plan.layer_totals()
        if total.layer in layers and total.layer != HISTORY
    )


def layers_through(cut_off: Layer) -> tuple[Layer, ...]:
    return LAYERS[: LAYERS.index(cut_off) + 1]
