"""What one run saved, for the documents in the Archive and the report about it."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from pathlib import Path

from private_sync.archive import CopyResult, SavedFile
from private_sync.checkout import CheckoutScan, Notice, ScannedFile
from private_sync.databases import Databases
from private_sync.file_modes import umask_of
from private_sync.git_directory_copy import GitDirectoryCopy
from private_sync.git_history import GitRecord
from private_sync.layers import HISTORY, LAYERS, Layer, layers_through
from private_sync.old_archives import OldArchives
from private_sync.outside_links import LinkedPlace
from private_sync.plan import NestedPlan, Plan
from private_sync.saved_state import BUNDLE

MANIFEST = "manifest.json"
NOT_INCLUDED = "NOT-INCLUDED.md"
RESTORE = "RESTORE.md"


@dataclass(frozen=True, slots=True)
class BackedUpFile:
    """A file that a run tried to save. `directory` is that of its Checkout."""

    directory: str
    scanned: ScannedFile
    result: CopyResult


@dataclass(kw_only=True)
class SavedRepository:
    """What an Archive has of one repository, or of a plain directory.

    `directory` is where its git files are in the Archive, and is empty for the Project
    itself. `git` is None for a plain directory, and if git failed. `git_copy` is the
    copy of the git directory that takes the place of the history then. `git_files` is
    what else the Archive holds of git, by path below `directory`, and is empty if the
    Cut-off leaves the history out.
    """

    plan: Plan
    cut_off: Layer
    directory: str = ""
    git: GitRecord | None = None
    git_copy: GitDirectoryCopy | None = None
    git_files: dict[str, SavedFile] = field(default_factory=dict)

    @property
    def layers(self) -> tuple[Layer, ...]:
        return layers_through(self.cut_off)

    def place_of(self, name: str) -> str:
        """The place in the Archive of something of git, such as `git`."""
        return f"{self.directory}/{name}" if self.directory else name

    @cached_property
    def umask(self) -> int | None:
        """What the files of the repository usually keep from others. None for a plain
        directory, whose files are all saved with their modes."""
        git_directory = self.plan.project.git_directory
        return None if git_directory is None else umask_of(git_directory)

    @property
    def bundle(self) -> SavedFile | None:
        """The history. None if the Cut-off leaves it out, or there are no commits."""
        return self.git_files.get(BUNDLE)

    @property
    def includes_history(self) -> bool:
        return HISTORY in self.layers

    @property
    def git_size(self) -> int:
        """The bytes of everything of git before compression."""
        of_git = dict(self.git_files)
        if self.git_copy is not None:
            of_git |= self.git_copy.files
        return sum(file.size for file in of_git.values())


@dataclass(kw_only=True)
class SavedNested(SavedRepository):
    """A nested repository. The Archive has its files with those of the Project."""

    plan: NestedPlan


@dataclass(kw_only=True)
class Backup(SavedRepository):
    """One Archive. Its lists fill up while it is written.

    `problems` and `notes` are about single Checkouts and their files, or nested
    repositories, and come in addition to those of the Project in `plan`.
    `databases` are those that the Archive doesn't have, and `size` is that of the
    Archive. `outside_links` are the symlinks in it that lead outside the Project.
    `old_archives` is None unless the Target has a number to keep and this
    Archive has no problems. `free_space` is what the Target has left in bytes after all
    this, or None if it doesn't say.
    """

    machine: str
    include_worktrees: bool
    path: Path
    created: datetime
    databases: Databases
    outside_links: list[LinkedPlace]
    nested: list[SavedNested]
    size: int = 0
    old_archives: OldArchives | None = None
    free_space: int | None = None
    files: list[BackedUpFile] = field(default_factory=list)
    problems: list[tuple[CheckoutScan, Notice]] = field(default_factory=list)
    notes: list[tuple[CheckoutScan, Notice]] = field(default_factory=list)

    @property
    def layers_left_out(self) -> tuple[Layer, ...]:
        return tuple(layer for layer in LAYERS if layer not in self.layers)

    @property
    def content_size(self) -> int:
        """The bytes of the content before compression, as `--max-size` counts them."""
        of_git = sum(it.git_size for it in (self, *self.nested))
        return files_size(self.plan, self.cut_off) + of_git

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
