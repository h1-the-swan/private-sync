"""Render the summary at the end of a run over several Projects."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from private_sync.backup_record import Backup
from private_sync.layers import LAYERS
from private_sync.paths import display_path
from private_sync.preview import Preview
from private_sync.quantities import count, format_size
from private_sync.several_projects import FoundProjects, Result

_MAX_NOTICES = 20
_MAX_REASON = 150


@dataclass(frozen=True)
class PreviewTotals:
    """What the summary needs of a preview. `sizes` are of Archives, by Cut-off."""

    sizes: tuple[int, ...]
    problems: int

    @classmethod
    def of(cls, preview: Preview) -> PreviewTotals:
        plan = preview.plan
        problems = len(plan.checkout_problems)
        sizes = tuple(preview.archive_sizes().values())
        return cls(sizes, len(plan.problems) + problems)


@dataclass(frozen=True)
class BackupTotals:
    """What the summary needs of a backup. `deleted` counts old Archives."""

    size: int
    problems: int
    deleted: int
    not_deleted: int

    @classmethod
    def of(cls, backup: Backup) -> BackupTotals:
        old = backup.old_archives
        return cls(
            backup.size,
            len(backup.plan.problems) + len(backup.problems),
            len(old.deleted) if old else 0,
            # `error` means that none could be deleted, without a number.
            (len(old.failed) or int(old.error is not None)) if old else 0,
        )


def render_preview_summary(
    found: FoundProjects,
    results: Sequence[Result[PreviewTotals]],
    describe: Callable[[Exception], str],
    stopped: str | None,
) -> str:
    """The sizes of all Projects. `describe` says why one failed."""
    names = [layer.name for layer in LAYERS]
    lines = _found_notices(found)
    lines += ["Estimated size as Archives, by Cut-off:", _sizes_row(names, "")]
    for result in results:
        path = _path(found, result)
        if result.done is not None:
            sizes = map(format_size, result.done.sizes)
            lines.append(_sizes_row(sizes, path + _problems(result.done.problems)))
        else:
            state = _state(result, describe)
            lines.append(_sizes_row(["-"] * len(names), f"{path}: {state}"))
    done = [result.done for result in results if result.done is not None]
    totals = [sum(sizes) for sizes in zip(*(it.sizes for it in done), strict=True)]
    label = f"total of {count(len(done), 'Project')}"
    lines += [
        _sizes_row(map(format_size, totals or [0] * len(names)), label),
        "",
        *([f"The preview was {stopped}."] if stopped else []),
        "`private-sync preview` for a single Project explains more and suggests Rules.",
    ]
    return "\n".join(lines) + "\n"


def render_backup_summary(
    found: FoundProjects,
    results: Sequence[Result[BackupTotals]],
    describe: Callable[[Exception], str],
    stopped: str | None,
) -> str:
    """One line for each Project. `describe` says why one failed."""
    lines = _found_notices(found)
    lines += [f"Projects in {display_path(str(found.directory))}:"]
    for result in results:
        path, size, done = _path(found, result), "-", result.done
        if done is not None:
            state = "incomplete" if done.problems else "saved"
            size = format_size(done.size)
            path += _problems(done.problems)
            if done.deleted:
                path += f", deleted {count(done.deleted, 'older Archive')}"
            if done.not_deleted:
                path += ", couldn't delete older Archives"
        else:
            state, _, reason = _state(result, describe).partition(": ")
            path += f": {reason}" if reason else ""
        lines.append(f"  {state:<11}  {size:>9}  {path}")
    done = [result.done for result in results if result.done is not None]
    incomplete = sum(it.problems > 0 for it in done)
    failed = sum(result.error is not None for result in results)
    unfinished = len(results) - len(done) - failed
    size = format_size(sum(it.size for it in done))
    total = f"Saved {count(len(done), 'Archive')} with {size}"
    total += f", {incomplete:,} of them incomplete" if incomplete else ""
    total += f". Failed: {failed:,}" if failed else ""
    total += f". Not done: {unfinished:,}" if unfinished else ""
    lines += ["", total, *([f"The run was {stopped}."] if stopped else [])]
    return "\n".join(lines) + "\n"


def _found_notices(found: FoundProjects) -> list[str]:
    """What the search for Projects came across, above the summary."""
    outside = list(map(display_path, found.outside))
    unsearched = [
        f"{display_path(path)}: {reason}" for path, reason in found.unsearched.items()
    ]
    ignored = list(map(display_path, found.ignored))
    return [
        *_section("In no git repository, so not included", outside),
        *_section(
            "Not searched because of a built-in ignore, so any Project in them isn't "
            "included",
            ignored,
        ),
        *_section(
            "Directories that can't be searched, so any Project in them isn't included",
            unsearched,
        ),
    ]


def _section(title: str, lines: Sequence[str]) -> list[str]:
    if not lines:
        return []
    shown = [f"  {line}" for line in lines[:_MAX_NOTICES]]
    if len(lines) > _MAX_NOTICES:
        shown.append(f"  and {len(lines) - _MAX_NOTICES:,} more")
    return [f"{title}:", *shown, ""]


def _path(found: FoundProjects, result: Result) -> str:
    return display_path(found.short_path(result.path))


def _state(result: Result, describe: Callable[[Exception], str]) -> str:
    if result.error is not None:
        # The rest of a long message was printed when it happened.
        text = describe(result.error).strip()
        text = text.replace(f"{display_path(str(result.path))}/", "")
        first_line = text.partition("\n")[0].rstrip(":")
        if len(first_line) > _MAX_REASON:
            first_line = first_line[: _MAX_REASON - 3] + "..."
        return f"failed: {first_line}"
    return "stopped" if result.was_started else "not started"


def _problems(number: int) -> str:
    return f": {count(number, 'problem')}" if number else ""


def _sizes_row(sizes: Iterable[str], label: str) -> str:
    columns = zip(LAYERS, sizes, strict=True)
    cells = "".join(f"{size:>{max(9, len(it.name)) + 2}}" for it, size in columns)
    return f"{cells}  {label}".rstrip()
