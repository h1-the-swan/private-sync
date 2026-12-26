"""Find out what to tell the user about a plan, as data for any kind of output."""

from __future__ import annotations

from dataclasses import dataclass

from private_sync.contents import CheckoutContents, sample_contents
from private_sync.databases import Databases, find_databases
from private_sync.large_items import LargeItem, add_suggestions, find_large_items
from private_sync.layers import HISTORY, LAYERS
from private_sync.plan import Plan
from private_sync.rule_checks import RuleWarning, check_rules

VERY_LARGE_HISTORY = "very-large-history"
VERY_LARGE_HISTORY_SIZE = 500 * 1024 * 1024


@dataclass
class Preview:
    """A plan with estimates, and what stands out in it.

    `contents` has an entry for each scan in the plan, in the same order. `large_items`
    is cut to the number asked for, and `more_large_items` holds the rest, which have no
    suggestions. `top` is that number, which also applies to other lists.
    """

    plan: Plan
    contents: list[CheckoutContents]
    large_items: list[LargeItem]
    more_large_items: list[LargeItem]
    databases: Databases
    rule_warnings: list[RuleWarning]
    top: int

    @property
    def has_very_large_history(self) -> bool:
        return (self.plan.history_size or 0) > VERY_LARGE_HISTORY_SIZE

    def archive_sizes(self) -> dict[str, int]:
        """The estimated size in bytes of an Archive, by the name of its Cut-off.

        Each file counts on its own, so leaving one out doesn't change the others.
        """
        # What git stores is compressed already.
        by_layer = dict.fromkeys((layer.name for layer in LAYERS), 0)
        by_layer[HISTORY.name] = self.plan.history_size or 0
        for checkout in self.contents:
            for content in checkout.contents:
                by_layer[content.layer] += content.compressed_size
        sizes: dict[str, int] = {}
        total = 0
        for name, size in by_layer.items():
            total += size
            sizes[name] = total
        return sizes


def preview_plan(plan: Plan, *, top: int) -> Preview:
    """Look into the content of a plan. This reads parts of every file it would copy.

    `top` is how many large items to make suggestions for.
    """
    contents = sample_contents(plan.checkouts)
    items = find_large_items(contents)
    separate = {str(path) for path in plan.project.separate_directories}
    for item in items[:top]:
        add_suggestions(item, contents, plan.rules, separate)
    return Preview(
        plan,
        contents,
        items[:top],
        items[top:],
        find_databases(contents, separate),
        check_rules(plan, separate),
        top,
    )
