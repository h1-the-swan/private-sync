"""Find what takes the most space in a plan, and suggest Rules for it."""

from __future__ import annotations

import os
import stat
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field

from private_sync.checkout import (
    GIT_FAILED,
    IGNORED_REPOSITORY,
    UNREADABLE,
    CheckoutScan,
)
from private_sync.contents import CheckoutContents, Content
from private_sync.ignored_content import walk_ignored
from private_sync.layers import (
    EVERYTHING_ELSE,
    EXTRAS,
    HISTORY,
    LAYERS,
    NEVER,
    is_unsaved,
    layers_through,
)
from private_sync.lfs_objects import LfsObjects
from private_sync.paths import display_path
from private_sync.plan import NestedPlan
from private_sync.quantities import count
from private_sync.rules import Rules, exact_pattern
from private_sync.sampling import sample_files

LARGE_DIRECTORY = "large-directory"
LARGE_FILE = "large-file"
MOVE_TO_EXTRAS = "move-to-extras"
LEAVE_OUT = "leave-out"
MOVE_TO_EVERYTHING_ELSE = "move-to-everything-else"

# Why a suggestion isn't made.
BRINGS_BACK_IGNORED = "brings-back-ignored"
GIT_STATE_UNKNOWN = "git-state-unknown"
HOLDS_EARLIER_LAYERS = "holds-earlier-layers"
HOLDS_NESTED_REPOSITORY = "holds-nested-repository"
HOLDS_UNREADABLE = "holds-unreadable"
HOLDS_UNSAVED = "holds-unsaved"
NAME_NOT_PRINTABLE = "name-not-printable"
OVERRIDES_RULE = "overrides-rule"
SAVED_WITH_HISTORY = "saved-with-history"
_SAVED_WITH_HISTORY = "the history would have to have the same content of Git LFS"
_NAME_NOT_PRINTABLE = "its name has characters that can't be shown in a Rules line"

# In bytes. Anything over this size is large.
LARGE_SIZE = 100 * 1024 * 1024
# A directory must also hold at least one part in this many of its Layer.
_LAYER_SHARE = 10

# A move that saves less than one part in this many of an item isn't worth a suggestion.
_MIN_MOVE_SHARE = 100

# A move may bring back this many Ignored files, if they are at most one part in
# `_BROUGHT_BACK_SHARE` of the size of what is moved.
_MAX_BROUGHT_BACK = 1000
_BROUGHT_BACK_SHARE = 100


@dataclass(frozen=True, slots=True)
class Saving:
    """What a suggestion takes out of a backup with this Cut-off, in bytes.

    `archive_size` is an estimate. Both are negative if the backup grows.
    """

    cut_off: str
    size: int
    archive_size: int


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A line to add at the end of a Project's Rules, and what it saves on its own.

    `needs_confirmation` means that the content would be in no backup, so the user must
    say that it can be recreated. `savings` has one entry for each Cut-off.
    """

    code: str
    rule: str
    savings: tuple[Saving, ...]
    needs_confirmation: bool


@dataclass(frozen=True, slots=True)
class Withheld:
    """Why the suggestion with this code isn't made.

    `reason_code` is stable, and `reason` may be reworded.
    """

    code: str
    reason_code: str
    reason: str


@dataclass
class LargeItem:
    """A large file or directory at one path, in every Checkout that has it.

    The path of a directory ends in "/". `contents` has an entry for each Checkout with
    anything at the path. `large_files` are the large files in a directory, largest
    first.
    """

    path: str
    contents: list[tuple[CheckoutContents, list[Content]]]
    suggestions: list[Suggestion] = field(default_factory=list)
    withheld: list[Withheld] = field(default_factory=list)

    @property
    def code(self) -> str:
        return LARGE_DIRECTORY if self.path.endswith("/") else LARGE_FILE

    @property
    def all_contents(self) -> list[Content]:
        return [content for _, contents in self.contents for content in contents]

    @property
    def size(self) -> int:
        return sum(content.size for content in self.all_contents)

    @property
    def compressed_size(self) -> int:
        return sum(content.compressed_size for content in self.all_contents)

    @property
    def large_files(self) -> list[tuple[CheckoutScan, Content]]:
        if self.code == LARGE_FILE:
            return []
        large = [
            (checkout.scan, content)
            for checkout, contents in self.contents
            for content in contents
            if content.size > LARGE_SIZE
        ]
        return sorted(large, key=lambda entry: (-entry[1].size, entry[1].path))

    def sizes_by_layer(self) -> dict[str, int]:
        sizes = _by_layer(self.all_contents, lambda content: content.size)
        return {name: size for name, size in sizes.items() if size}


@dataclass(frozen=True)
class LargestItem:
    """What one Layer has at one path, in every Checkout that has some of it.

    The path of a directory ends in "/". `checkouts` has the names of the linked
    worktrees, and None for the main checkout.
    """

    path: str
    files: int
    size: int
    checkouts: list[str | None]


@dataclass(frozen=True)
class LargestOfLayer:
    """The start of a list that covers every file of a Layer once, largest first."""

    layer: str
    items: list[LargestItem]
    more: int
    more_size: int


@dataclass(frozen=True)
class WorktreeExtras:
    """What a linked worktree has in `extras`, and its largest directory there.

    `item` is everything at the path of that directory, in every Checkout and Layer,
    because a Rule for the path applies to all of it. Worktrees with the same directory
    share it. A file at the top of the worktree counts like a directory.
    """

    scan: CheckoutScan
    files: int
    size: int
    largest_files: int
    largest_size: int
    item: LargeItem


@dataclass(frozen=True)
class WorktreesWithExtras:
    """The linked worktrees with the most in `extras`, and how many others have some."""

    worktrees: list[WorktreeExtras]
    more: int
    more_size: int


def sizes_by_path(checkouts: list[CheckoutContents]) -> dict[str, Counter[str]]:
    """The size of every file and directory in each Layer, over all Checkouts.

    The path "" is the whole Layer.
    """
    sizes: dict[str, Counter[str]] = {layer.name: Counter() for layer in LAYERS}
    for checkout in checkouts:
        for content in checkout.contents:
            of_layer = sizes[content.layer]
            path = content.path
            while path:
                of_layer[path] += content.size
                path = _parent(path)
            of_layer[""] += content.size
    return sizes


def find_large_items(
    checkouts: list[CheckoutContents], sizes: dict[str, Counter[str]]
) -> list[LargeItem]:
    """The large files and directories of each Layer, largest first.

    `sizes` is from `sizes_by_path`. Of nested directories, the deepest one that holds
    more than half of the outermost is chosen, and large files in it aren't listed on
    their own.
    """
    paths = {
        path for of_layer in sizes.values() for path in _choose(of_layer, LARGE_SIZE)
    }
    items: list[LargeItem] = []
    for path in paths:
        matching = [(checkout, checkout.matching(path)) for checkout in checkouts]
        items.append(LargeItem(path, [found for found in matching if found[1]]))
    return sorted(items, key=lambda item: (-item.size, item.path))


def find_largest(
    checkouts: list[CheckoutContents], sizes: dict[str, Counter[str]], limit: int
) -> list[LargestOfLayer]:
    """At most `limit` files and directories of each Layer that has files to copy.

    `sizes` is from `sizes_by_path`. Directories are chosen as for large items.
    """
    found: list[LargestOfLayer] = []
    for layer, of_layer in sizes.items():
        if layer == HISTORY.name or not of_layer:
            continue
        paths = sorted(_choose(of_layer), key=lambda path: (-of_layer[path], path))
        items = [_largest_item(path, layer, checkouts) for path in paths[:limit]]
        more = paths[limit:]
        more_size = sum(of_layer[path] for path in more)
        found.append(LargestOfLayer(layer, items, len(more), more_size))
    return found


def _largest_item(
    path: str, layer: str, checkouts: list[CheckoutContents]
) -> LargestItem:
    files = size = 0
    worktrees: list[str | None] = []
    for checkout in checkouts:
        # A file here can be a directory in another Checkout, which is a separate item.
        contents = [
            content
            for content in checkout.matching(path)
            if content.layer == layer and (path.endswith("/") or content.path == path)
        ]
        if contents:
            files += len(contents)
            size += sum(content.size for content in contents)
            worktrees.append(checkout.scan.worktree)
    return LargestItem(path, files, size, worktrees)


def find_worktrees_with_extras(
    checkouts: list[CheckoutContents], limit: int
) -> WorktreesWithExtras:
    """At most `limit` linked worktrees with something in `extras`, largest first."""
    found: list[tuple[int, str, CheckoutContents]] = []
    for checkout in checkouts:
        in_extras = [it.size for it in checkout.contents if it.layer == EXTRAS.name]
        if in_extras and checkout.scan.worktree is not None:
            found.append((sum(in_extras), checkout.scan.worktree, checkout))
    found.sort(key=lambda entry: (-entry[0], entry[1]))
    items: dict[str, LargeItem] = {}
    worktrees: list[WorktreeExtras] = []
    for size, _, checkout in found[:limit]:
        sizes = sizes_by_path([checkout])[EXTRAS.name]
        path = _largest_directory(sizes)
        if path not in items:
            matching = [(other, other.matching(path)) for other in checkouts]
            items[path] = LargeItem(path, [entry for entry in matching if entry[1]])
        largest = _largest_item(path, EXTRAS.name, [checkout])
        files = sum(it.layer == EXTRAS.name for it in checkout.contents)
        worktrees.append(
            WorktreeExtras(
                checkout.scan, files, size, largest.files, largest.size, items[path]
            )
        )
    more = found[limit:]
    return WorktreesWithExtras(worktrees, len(more), sum(entry[0] for entry in more))


def _largest_directory(sizes: Counter[str]) -> str:
    """The deepest directory with more than half of the largest one at the top.

    A file at the top counts like a directory. `sizes` are those of one Layer's paths.
    """
    at_top = [path for path in sizes if path and not _parent(path)]
    largest = min(at_top, key=lambda path: (-sizes[path], path))
    if not largest.endswith("/"):
        return largest
    with_most = [
        path
        for path, size in sizes.items()
        if path.startswith(largest) and path.endswith("/") and size * 2 > sizes[largest]
    ]
    # Each of these is inside the one before it.
    return max(with_most, key=len, default=largest)


def _parent(path: str) -> str:
    """The directory that a path is in, ending in "/", or "" for the Checkout."""
    directory, slash, _ = path.removesuffix("/").rpartition("/")
    return directory + slash


def _choose(sizes: Counter[str], larger_than: int | None = None) -> Iterator[str]:
    """Choose from the sizes of one Layer's paths, where "" is the whole Layer.

    With `larger_than`, only paths over that size count, and directories that hold much
    of the Layer. Without it, every file is in exactly one of the chosen paths.
    """
    inside: dict[str, list[str]] = {}
    for path, size in sizes.items():
        if path and (larger_than is None or size > larger_than):
            inside.setdefault(_parent(path), []).append(path)

    def is_large(path: str) -> bool:
        if larger_than is None or not path.endswith("/"):
            return True
        return sizes[path] * _LAYER_SHARE >= sizes[""]

    to_visit = [*inside.get("", [])]
    while to_visit:
        outermost = to_visit.pop()
        # Each path here holds more than half of the outermost one.
        nested = [outermost]
        while deeper := [
            path
            for path in inside.get(nested[-1], [])
            if sizes[path] * 2 > sizes[outermost]
        ]:
            nested += deeper
        chosen = next((path for path in reversed(nested) if is_large(path)), None)
        if chosen is not None:
            yield chosen
            del nested[nested.index(chosen) :]
        to_visit += [
            path
            for directory in nested
            for path in inside.get(directory, [])
            if path not in nested and path != chosen
        ]


def add_suggestions(
    item: LargeItem,
    checkouts: list[CheckoutContents],
    rules: Rules,
    separate_directories: Collection[str],
    nested: Collection[NestedPlan],
    lfs: Collection[LfsObjects],
) -> None:
    """Suggest Rules for an item, or say why not.

    `separate_directories` is as for `walk_ignored`, and `nested` are the nested
    repositories of the plan. `lfs` has the objects that the history of each repository
    may have to have instead of a file.
    """
    pattern = exact_pattern(item.path)
    if pattern is None:
        item.withheld += [
            Withheld(MOVE_TO_EXTRAS, NAME_NOT_PRINTABLE, _NAME_NOT_PRINTABLE),
            Withheld(LEAVE_OUT, NAME_NOT_PRINTABLE, _NAME_NOT_PRINTABLE),
        ]
        return
    sizes = _by_layer(item.all_contents, lambda content: content.size)
    archive_sizes = _by_layer(
        item.all_contents, lambda content: content.compressed_size
    )
    saved_by_move = sum(sizes.values()) - sizes[EXTRAS.name]
    if saved_by_move * _MIN_MOVE_SHARE >= item.size:
        try:
            back, archive_back = _brought_back(
                item, checkouts, rules, separate_directories
            )
        except _TooMuchBroughtBack as exc:
            path = display_path(exc.path)
            reason = f"it would bring back Ignored content, such as {path}"
            item.withheld.append(Withheld(MOVE_TO_EXTRAS, BRINGS_BACK_IGNORED, reason))
        else:
            # Everything is still in the last Layer.
            moved = {**sizes, EXTRAS.name: sizes[EXTRAS.name] - sum(sizes.values())}
            moved[EXTRAS.name] -= back
            archive_moved = {**archive_sizes}
            archive_moved[EXTRAS.name] -= sum(archive_sizes.values()) + archive_back
            savings = _with_history(
                item, _savings(moved, archive_moved), EXTRAS.name, lfs
            )
            if savings is None:
                item.withheld.append(
                    Withheld(MOVE_TO_EXTRAS, SAVED_WITH_HISTORY, _SAVED_WITH_HISTORY)
                )
            else:
                rule = f"{EXTRAS.name} {pattern}"
                item.suggestions.append(
                    Suggestion(MOVE_TO_EXTRAS, rule, savings, needs_confirmation=False)
                )
    withheld = _reason_to_keep(item, nested, lfs)
    savings = _with_history(item, _savings(sizes, archive_sizes), None, lfs)
    if withheld is None and savings is None:
        withheld = Withheld(LEAVE_OUT, SAVED_WITH_HISTORY, _SAVED_WITH_HISTORY)
    if withheld is not None:
        item.withheld.append(withheld)
    elif savings is not None:
        rule = f"{NEVER} {pattern}"
        item.suggestions.append(
            Suggestion(LEAVE_OUT, rule, savings, needs_confirmation=True)
        )


def suggest_everything_else(
    item: LargeItem,
    checkouts: list[CheckoutContents],
    rules: Rules,
    separate_directories: Collection[str],
    nested: Collection[NestedPlan],
    lfs: Collection[LfsObjects],
) -> None:
    """Suggest a Rule that moves an item from `extras` to `everything-else`, or say why
    not. The options are those of `add_suggestions`.

    The line would apply to everything at the path, in every Checkout, so it must not
    move anything there to a later Layer.
    """
    pattern = exact_pattern(item.path)
    if pattern is None:
        withheld = Withheld(
            MOVE_TO_EVERYTHING_ELSE, NAME_NOT_PRINTABLE, _NAME_NOT_PRINTABLE
        )
        item.withheld.append(withheld)
        return
    withheld = _reason_not_to_move_up(item, checkouts, rules, nested)
    if withheld is not None:
        item.withheld.append(withheld)
        return
    try:
        back, archive_back = _brought_back(item, checkouts, rules, separate_directories)
    except _TooMuchBroughtBack as exc:
        place = _place(exc.path, exc.scan)
        reason = f"it would bring back Ignored content, such as {place}"
        item.withheld.append(
            Withheld(MOVE_TO_EVERYTHING_ELSE, BRINGS_BACK_IGNORED, reason)
        )
        return
    moved = [it for it in item.all_contents if it.layer == EXTRAS.name]
    sizes = _by_layer(moved, lambda content: content.size)
    archive_sizes = _by_layer(moved, lambda content: content.compressed_size)
    sizes[EVERYTHING_ELSE.name] = -sizes[EXTRAS.name] - back
    archive_sizes[EVERYTHING_ELSE.name] = -archive_sizes[EXTRAS.name] - archive_back
    savings = _add_history(
        moved, _savings(sizes, archive_sizes), EVERYTHING_ELSE.name, lfs
    )
    rule = f"{EVERYTHING_ELSE.name} {pattern}"
    item.suggestions.append(
        Suggestion(MOVE_TO_EVERYTHING_ELSE, rule, savings, needs_confirmation=False)
    )


def _checkout_name(scan: CheckoutScan) -> str:
    if scan.worktree is None:
        return "the main checkout"
    return f"worktree {display_path(scan.worktree)}"


def _place(path: str, scan: CheckoutScan) -> str:
    return f"{display_path(path)} in {_checkout_name(scan)}"


def _reason_not_to_move_up(
    item: LargeItem,
    checkouts: list[CheckoutContents],
    rules: Rules,
    nested: Collection[NestedPlan],
) -> Withheld | None:
    """Why `everything-else` may be a later Layer for some of the item, or against what
    the user's own Rules say, or None."""
    files = [
        (content.file, checkout.scan)
        for checkout, contents in item.contents
        for content in contents
    ]
    for layer in layers_through(EVERYTHING_ELSE)[:-1]:
        earlier = [it for it in files if it[0].assignment.layer == layer.name]
        if earlier:
            file, scan = min(earlier, key=lambda entry: entry[0].path)
            reason = (
                f"it would move {count(len(earlier), 'file')} out of {layer.name} to a "
                f"later Layer, such as {_place(file.path, scan)}"
            )
            return Withheld(MOVE_TO_EVERYTHING_ELSE, HOLDS_EARLIER_LAYERS, reason)
    if any(rule.layer is None for rule in rules.rules):
        # A file that `never` leaves to the history can become a copy with another Rule.
        files += [
            (file, checkout.scan)
            for checkout in checkouts
            for file in checkout.scan.files
            if file.assignment.layer == HISTORY.name
            and file.facts.rule is not None
            and file.facts.rule.layer is None
            and _is_matched(file.path, item.path)
        ]
    for file, scan in files:
        rule = file.facts.rule
        if rule is not None and rule.layer != EVERYTHING_ELSE.name:
            reason = (
                f"it would override line {rule.line}: {display_path(str(rule))}, which "
                f"matches {_place(file.path, scan)}"
            )
            return Withheld(MOVE_TO_EVERYTHING_ELSE, OVERRIDES_RULE, reason)
    return _reason_to_doubt_layers(item, checkouts, nested)


def _reason_to_doubt_layers(
    item: LargeItem,
    checkouts: list[CheckoutContents],
    nested: Collection[NestedPlan],
) -> Withheld | None:
    """Why some of the item may belong in an earlier Layer than the plan says."""
    for checkout, _ in item.contents:
        if checkout.scan.git_failed:
            name = _checkout_name(checkout.scan)
            reason = f"it may hold unsaved content, because git failed in {name}"
            return Withheld(MOVE_TO_EVERYTHING_ELSE, GIT_STATE_UNKNOWN, reason)

    def concerns_item(path: str) -> bool:
        directory = f"{path.removesuffix('/')}/"
        return _is_matched(directory, item.path) or item.path.startswith(directory)

    scans = [checkout.scan for checkout in checkouts]
    problems = [(it, scan) for scan in scans for it in scan.problems]
    failed = [
        (it.path, scan) for it, scan in problems if it.code == GIT_FAILED and it.path
    ]
    failed += [
        (repository.path, repository.outer)
        for repository in nested
        if repository.git_error is not None
        or any(scan.git_failed for scan in repository.checkouts)
    ]
    for path, scan in failed:
        if concerns_item(path):
            place = _place(path, scan)
            reason = f"git failed in {place}, which may hold unsaved content"
            return Withheld(MOVE_TO_EVERYTHING_ELSE, GIT_STATE_UNKNOWN, reason)
    for problem, scan in problems:
        if problem.code == UNREADABLE and concerns_item(problem.path):
            place = _place(problem.path, scan)
            reason = f"{place} can't be read, and may belong in an earlier Layer"
            return Withheld(MOVE_TO_EVERYTHING_ELSE, HOLDS_UNREADABLE, reason)
    return None


def _with_history(
    item: LargeItem,
    savings: tuple[Saving, ...],
    layer: str | None,
    lfs: Collection[LfsObjects],
) -> tuple[Saving, ...] | None:
    """What it saves to move an item to a Layer, or to none, if the history then has to
    have the same content. None if that leaves almost nothing."""
    if not lfs:
        return savings
    found = _add_history(item.all_contents, savings, layer, lfs)
    most = max(saving.size for saving in found)
    if found != savings and most * _MIN_MOVE_SHARE < item.size:
        return None
    return found


def _add_history(
    contents: Iterable[Content],
    savings: tuple[Saving, ...],
    layer: str | None,
    lfs: Collection[LfsObjects],
) -> tuple[Saving, ...]:
    """Add what the history gains or loses in Git LFS objects if files move to a Layer,
    or to none."""
    files = [content.file for content in contents]
    found = []
    for cut_off, saving in zip(LAYERS, savings, strict=True):
        size, archive_size = saving.size, saving.archive_size
        for of_one in lfs:
            added, removed = of_one.change_by_move(files, layer, cut_off)
            size += sum(it.size for it in removed) - sum(it.size for it in added)
            archive_size += of_one.compressed_size(removed)
            archive_size -= of_one.compressed_size(added)
        found.append(Saving(cut_off.name, size, archive_size))
    return tuple(found)


def _is_matched(path: str, item_path: str) -> bool:
    """Whether a Rule for exactly an item matches a path. Either may be a directory,
    whose path ends in "/"."""
    if item_path.endswith("/"):
        return path.startswith(item_path)
    return path == item_path or path.startswith(f"{item_path}/")


def _by_layer(
    contents: Iterable[Content], measure: Callable[[Content], int]
) -> dict[str, int]:
    sizes = dict.fromkeys((layer.name for layer in LAYERS), 0)
    for content in contents:
        sizes[content.layer] += measure(content)
    return sizes


def _savings(
    sizes: dict[str, int], archive_sizes: dict[str, int]
) -> tuple[Saving, ...]:
    """Add up what each Layer loses to what each Cut-off saves."""
    savings: list[Saving] = []
    size = archive_size = 0
    for layer in LAYERS:
        size += sizes[layer.name]
        archive_size += archive_sizes[layer.name]
        savings.append(Saving(layer.name, size, archive_size))
    return tuple(savings)


def _reason_to_keep(
    item: LargeItem, nested: Collection[NestedPlan], lfs: Collection[LfsObjects]
) -> Withheld | None:
    """Why the item may hold work that isn't saved anywhere else, or None."""
    if any(
        is_unsaved(content.file.facts, content.file.assignment)
        or any(content.file.lfs_object in of_one.lacking for of_one in lfs)
        for content in item.all_contents
    ):
        return Withheld(LEAVE_OUT, HOLDS_UNSAVED, "it holds unsaved content")
    for checkout, _ in item.contents:
        if checkout.scan.git_failed:
            reason = "it may hold unsaved content, because git failed"
            return Withheld(LEAVE_OUT, GIT_STATE_UNKNOWN, reason)
        for problem in checkout.scan.problems:
            if problem.code == UNREADABLE and _is_matched(problem.path, item.path):
                path = display_path(problem.path)
                reason = f"{path} can't be read, and may hold unsaved content"
                return Withheld(LEAVE_OUT, HOLDS_UNREADABLE, reason)
    scans = [checkout.scan for checkout, _ in item.contents]
    for repository in nested:
        # `never` would leave out its history as well.
        is_inside = _is_matched(f"{repository.path}/", item.path)
        if is_inside and repository.outer in scans and repository.may_be_only_here:
            path = display_path(repository.path)
            reason = (
                f"the nested repository {path} may have history that is on no remote"
            )
            return Withheld(LEAVE_OUT, HOLDS_NESTED_REPOSITORY, reason)
    return None


class _TooMuchBroughtBack(Exception):
    """A move would bring back much Ignored content, or some that a Rule leaves out."""

    def __init__(self, path: str, scan: CheckoutScan) -> None:
        super().__init__(path)
        self.path = path
        self.scan = scan


def _brought_back(
    item: LargeItem,
    checkouts: list[CheckoutContents],
    rules: Rules,
    separate_directories: Collection[str],
) -> tuple[int, int]:
    """The size of the Ignored files that a Rule for the item puts in a Layer, and an
    estimate of it compressed."""
    path = item.path.removesuffix("/")
    rule = rules.match(path, is_directory=path != item.path)
    is_kept_by_rule = rule is not None and rule.layer is not None
    limit = item.size // _BROUGHT_BACK_SHARE
    found: list[tuple[str, int]] = []
    total = 0
    for checkout in checkouts:
        for note in checkout.scan.notes:
            # With a Rule, it would be saved with its history.
            if note.code == IGNORED_REPOSITORY and _is_matched(note.path, item.path):
                raise _TooMuchBroughtBack(note.path, checkout.scan)
        for ignored in checkout.scan.ignored:
            if _is_matched(ignored.path, item.path):
                if ignored.assignment.rule_line is not None:
                    raise _TooMuchBroughtBack(ignored.path, checkout.scan)
                for file, info in walk_ignored(
                    checkout.scan, ignored.path, separate_directories
                ):
                    # What can't be read, or is a repository, may become a problem.
                    if info is None or os.path.basename(file) == ".git":
                        raise _TooMuchBroughtBack(ignored.path, checkout.scan)
                    if stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                        absolute = os.path.join(checkout.scan.root, file)
                        found.append((absolute, info.st_size))
                        total += info.st_size
                    if len(found) > _MAX_BROUGHT_BACK or total > limit:
                        raise _TooMuchBroughtBack(ignored.path, checkout.scan)
            elif ignored.path.endswith("/") and path.startswith(ignored.path):
                exists = os.path.lexists(os.path.join(checkout.scan.root, path))
                if exists and not is_kept_by_rule:
                    raise _TooMuchBroughtBack(ignored.path, checkout.scan)
    samples = sample_files(found)
    return total, sum(sample.compressed_size for sample in samples)
