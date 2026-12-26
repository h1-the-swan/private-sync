"""What one run saved, for the documents in the Archive and the report about it."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from private_sync.archive import CopyResult, SavedFile
from private_sync.checkout import CheckoutScan, Notice, ScannedFile
from private_sync.git_history import GitRecord
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.plan import Plan

MANIFEST = "manifest.json"
NOT_INCLUDED = "NOT-INCLUDED.md"
RESTORE = "RESTORE.md"
GIT_DIRECTORY = "git"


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

    `git` is None for a plain directory, and if git failed where no history was asked
    for. `bundle` is None if the Cut-off leaves the history out, or there are no
    commits. `problems` and `notes` are about single Checkouts and their files, and come
    in addition to those of the Project in `plan`.
    """

    plan: Plan
    cut_off: Layer
    machine: str
    include_worktrees: bool
    path: Path
    created: datetime
    git: GitRecord | None = None
    bundle: SavedFile | None = None
    size: int = 0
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
    def includes_history(self) -> bool:
        return HISTORY in self.layers

    @property
    def has_problems(self) -> bool:
        return bool(self.plan.problems or self.problems)

    def files_to_copy(self, scan: CheckoutScan) -> Iterator[ScannedFile]:
        """The files of a Checkout that need a copy, as the history has the others."""
        names = {layer.name for layer in self.layers} - {HISTORY.name}
        return (file for file in scan.files if file.assignment.layer in names)


def layers_through(cut_off: Layer) -> tuple[Layer, ...]:
    return LAYERS[: LAYERS.index(cut_off) + 1]
