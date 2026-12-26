"""Facts about files that help to judge whether they can be made again."""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from private_sync.checkout import ScannedFile
from private_sync.git_status import GitError, GitignoreRule, gitignore_rules
from private_sync.large_items import LargeItem
from private_sync.layers import LAYERS, Assignment, GitState

# git runs once for each Checkout, and there can be dozens.
_THREADS = 8


@dataclass
class Amount:
    files: int = 0
    size: int = 0

    def add(self, file: ScannedFile) -> None:
        self.files += 1
        self.size += file.facts.size


def by_extension(files: Iterable[ScannedFile]) -> list[tuple[str, Amount]]:
    """The files by the end of their name in lower case, largest total first."""
    amounts: dict[str, Amount] = {}
    for file in files:
        extension = os.path.splitext(file.path)[1].lower()
        amounts.setdefault(extension, Amount()).add(file)
    return sorted(amounts.items(), key=lambda item: (-item[1].size, item[0]))


def by_assignment(
    files: Iterable[ScannedFile],
) -> list[tuple[Assignment, GitState, Amount]]:
    """The files by why they are in their Layer, in the order of the Layers."""
    amounts: dict[tuple[Assignment, GitState], Amount] = {}
    for file in files:
        key = (file.assignment, file.facts.git_state)
        amounts.setdefault(key, Amount()).add(file)
    order = [layer.name for layer in LAYERS]
    groups = [(*key, amount) for key, amount in amounts.items()]
    return sorted(
        groups,
        key=lambda group: (
            order.index(group[0].layer),
            -group[2].size,
            group[0].rule_line or 0,
            group[0].reason,
            group[1].name,
        ),
    )


def by_gitignore_rule(
    items: Sequence[LargeItem],
) -> list[list[tuple[GitignoreRule, Amount]] | None]:
    """For each item, the lines that make git ignore its files, largest total first.

    An entry is None if git couldn't say. git is asked once for each Checkout.
    """
    paths: dict[Path, list[str]] = {}
    for item in items:
        for checkout, contents in item.contents:
            paths.setdefault(checkout.scan.root, []).extend(
                content.path for content in contents if _is_gitignored(content.file)
            )

    def ask(root: Path) -> dict[str, GitignoreRule] | None:
        try:
            return gitignore_rules(root, paths[root]) if paths[root] else {}
        except GitError:
            return None

    with ThreadPoolExecutor(_THREADS) as pool:
        answers = dict(zip(paths, pool.map(ask, paths), strict=True))

    result: list[list[tuple[GitignoreRule, Amount]] | None] = []
    for item in items:
        amounts: dict[GitignoreRule, Amount] | None = {}
        for checkout, contents in item.contents:
            rules = answers[checkout.scan.root]
            if rules is None:
                amounts = None
                break
            for content in contents:
                rule = rules.get(content.path)
                if rule is not None:
                    amounts.setdefault(rule, Amount()).add(content.file)
        result.append(
            None
            if amounts is None
            else sorted(
                amounts.items(),
                key=lambda entry: (
                    -entry[1].size,
                    entry[0].source,
                    entry[0].line,
                    entry[0].pattern,
                ),
            )
        )
    return result


def _is_gitignored(file: ScannedFile) -> bool:
    return file.facts.git_state is GitState.GITIGNORED
