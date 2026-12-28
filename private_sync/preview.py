"""Find out what to tell the user about a plan, as data for any kind of output."""

from __future__ import annotations

from dataclasses import dataclass

from private_sync.config import project_settings_lines
from private_sync.contents import CheckoutContents, sample_contents
from private_sync.databases import Databases, find_databases
from private_sync.git_status import GitError
from private_sync.history import HistoryForm, estimate_history_size, history_form
from private_sync.large_items import (
    LargeItem,
    LargestOfLayer,
    WorktreesWithExtras,
    add_suggestions,
    find_large_items,
    find_largest,
    find_worktrees_with_extras,
    sizes_by_path,
    suggest_everything_else,
)
from private_sync.layers import HISTORY, LAYERS
from private_sync.only_here import OnlyHere, find_only_here
from private_sync.outside_links import LinkedPlace, find_outside_links
from private_sync.plan import Plan
from private_sync.rule_checks import RuleWarning, check_rules

# How long lists are without `--top`. What is largest is listed for each Layer.
DEFAULT_TOP = 10
DEFAULT_LARGEST_TOP = 3

VERY_LARGE_HISTORY = "very-large-history"
# About where the history alone makes an Archive slow to upload or to copy to a USB
# drive. Few projects get there without large files in old commits.
VERY_LARGE_HISTORY_SIZE = 500 * 1024 * 1024


@dataclass(frozen=True)
class HistorySaving:
    """How to make a very large history smaller: `lines` for the user's config, and the
    estimated size in bytes with them."""

    lines: str
    size: int


@dataclass
class Preview:
    """A plan with estimates, and what stands out in it.

    `contents` has an entry for each scan in the plan, in the same order. `large_items`
    is cut to the number asked for, and `more_large_items` holds the rest, which have no
    suggestions. `top` is that number, which also applies to other lists. `largest` has
    an entry for each Layer with files to copy, in the order of the Layers.
    `history_saving` is None unless the history is very large and mostly on a remote.
    `only_here` is None for a plain directory and if git can't use the repository.
    """

    plan: Plan
    contents: list[CheckoutContents]
    large_items: list[LargeItem]
    more_large_items: list[LargeItem]
    largest: list[LargestOfLayer]
    worktrees_with_extras: WorktreesWithExtras
    databases: Databases
    outside_links: list[LinkedPlace]
    rule_warnings: list[RuleWarning]
    top: int
    only_here: OnlyHere | None = None
    history_saving: HistorySaving | None = None

    @property
    def has_very_large_history(self) -> bool:
        return self.history_size > VERY_LARGE_HISTORY_SIZE

    @property
    def history_size(self) -> int:
        """The estimated size of the Layer `history` in bytes."""
        return self.plan.size_of_all_history + self.plan.lfs_size()

    def archive_sizes(self) -> dict[str, int]:
        """The estimated size in bytes of an Archive, by the name of its Cut-off.

        Each file counts on its own, so leaving one out doesn't change the others.
        """
        # What git stores is compressed already.
        by_layer = dict.fromkeys((layer.name for layer in LAYERS), 0)
        by_layer[HISTORY.name] = self.plan.size_of_all_history
        for checkout in self.contents:
            for content in checkout.contents:
                by_layer[content.layer] += content.compressed_size
        sizes: dict[str, int] = {}
        total = 0
        for layer in LAYERS:
            total += by_layer[layer.name]
            objects = sum(
                lfs.compressed_size(lfs.to_save(layer)) for lfs in self.plan.all_lfs
            )
            sizes[layer.name] = total + objects
        return sizes


def preview_plan(plan: Plan, *, top: int | None = None) -> Preview:
    """Look into the content of a plan. This reads parts of every file it would copy.

    `top` is how many large items to make suggestions for, and the length of the other
    lists. Without it, each list has its default length.
    """
    largest_top = DEFAULT_LARGEST_TOP if top is None else top
    top = DEFAULT_TOP if top is None else top
    contents = sample_contents(plan.checkouts)
    for lfs in plan.all_lfs:
        lfs.sample()
    sizes = sizes_by_path(contents)
    items = find_large_items(contents, sizes)
    separate = {str(path) for path in plan.project.separate_directories}
    for item in items[:top]:
        add_suggestions(item, contents, plan.rules, separate, plan.nested, plan.all_lfs)
    with_extras = find_worktrees_with_extras(contents, top)
    # Worktrees can share an item.
    for item in {it.item.path: it.item for it in with_extras.worktrees}.values():
        suggest_everything_else(
            item, contents, plan.rules, separate, plan.nested, plan.all_lfs
        )
    preview = Preview(
        plan,
        contents,
        items[:top],
        items[top:],
        find_largest(contents, sizes, largest_top),
        with_extras,
        find_databases(contents, separate),
        find_outside_links(plan),
        check_rules(plan, separate),
        top,
        find_only_here(plan),
    )
    if preview.has_very_large_history:
        preview.history_saving = _history_saving(preview)
    return preview


def _history_saving(preview: Preview) -> HistorySaving | None:
    plan = preview.plan
    git_directory, record = plan.project.git_directory, plan.record
    lines = project_settings_lines(plan.project.root)
    if git_directory is None or record is None or lines is None:
        return None
    if plan.history_form is not HistoryForm.BUNDLE:
        return None
    try:
        form = history_form(record, only_unpushed=True)
        if form is not HistoryForm.UNPUSHED_COMMITS:
            return None
        size, _ = estimate_history_size(git_directory, record, form)
    except GitError:
        return None
    saved = (plan.history_size or 0) - size
    return HistorySaving(lines, preview.history_size - saved) if saved > 0 else None
