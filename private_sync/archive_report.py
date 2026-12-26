"""Render what `verify` and `restore` found as text for people.

Most of it comes from the Archive, so everything is made printable first.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from private_sync.manifest_reader import Manifest, SavedCheckout, SavedNotice
from private_sync.paths import display_path, printable
from private_sync.report import format_size
from private_sync.restore import Restoration
from private_sync.verify import Verification

_MAX_ITEMS = 20


def render_verification(verification: Verification) -> str:
    manifest = verification.manifest
    history = ", and git accepts the history" if manifest.includes_history else ""
    lines = [
        f"Intact: every file matches its checksum{history}",
        *_facts(manifest),
        "This shows that the Archive is whole. It can't show who made it.",
    ]
    if verification.odd_objects is not None:
        title = "Objects that are whole, but break a rule of git's format"
        lines += _section(title, verification.odd_objects.splitlines())
    lines += _saved_notices(manifest)
    lines += _section("Problems that a restore would have", verification.problems)
    return "\n".join(lines) + "\n"


def render_restoration(restoration: Restoration) -> str:
    manifest = restoration.manifest
    lines = [f"Restored: {_path(restoration.root)}", *_facts(manifest)]
    lines += _section("Linked worktrees", _restored_worktrees(restoration), whole=True)
    lines += _section(
        "Checkouts that aren't in the Archive",
        [_absent(item) for item in manifest.checkouts if not item.is_included],
    )
    if manifest.includes_history:
        lines += [
            "",
            "Archives don't have these yet: stashes, staged content, git's config and "
            "hooks, the",
            "upstream of each branch, and which files were deleted without a commit. "
            "Those files",
            "are back.",
        ]
    elif manifest.is_repository:
        title = (
            "The Archive has no git history, so these hold only the saved files. Put "
            "them over a checkout of"
        )
        lines += _section(title, _commits(restoration))
    lines += _section(
        "Commits of worktrees that weren't restored, which had no branch",
        [f"{name}: {display_path(of)}" for name, of in restoration.kept_refs.items()],
    )
    lines += _links(restoration)
    lines += _saved_notices(manifest)
    lines += _section("Problems while restoring", restoration.problems)
    return "\n".join(lines) + "\n"


def _facts(manifest: Manifest) -> list[str]:
    size = sum(file.size for file in manifest.files.values())
    lines = [
        f"Project: {display_path(manifest.path)}, saved {manifest.created} on the "
        f"Machine {display_path(manifest.machine)}",
        f"Layers: {', '.join(manifest.layers)}",
    ]
    if manifest.layers_left_out:
        lines.append(f"Left out: {', '.join(manifest.layers_left_out)}")
    lines.append(f"Files: {len(manifest.files):,}, {format_size(size)}")
    if manifest.includes_history and manifest.git is not None:
        lines.append(f"Branches, tags and other refs: {len(manifest.git.refs):,}")
    return [printable(line) for line in lines]


def _restored_worktrees(restoration: Restoration) -> list[str]:
    return [
        f"{display_path(item.worktree)}: {_path(restoration.places[item.directory])}, "
        f"was {display_path(item.path or '')}"
        for item in restoration.manifest.checkouts
        if item.is_included and item.worktree is not None
    ]


def _absent(checkout: SavedCheckout) -> str:
    name = display_path(checkout.worktree or "main checkout")
    if checkout.state == "missing":
        return f"{name}: its files couldn't be found when the Archive was made"
    return f"{name}: left out by `--no-worktrees`"


def _commits(restoration: Restoration) -> list[str]:
    """The commit that the files of each restored Checkout belong to."""
    items = []
    for checkout in restoration.manifest.checkouts:
        place = restoration.places.get(checkout.directory)
        if place is not None:
            commit = checkout.head.commit if checkout.head else None
            items.append(f"{_path(place)}: {commit or 'no known commit'}")
    return items


def _links(restoration: Restoration) -> list[str]:
    links = restoration.links
    lines = []
    if links.repointed:
        lines = [
            "",
            f"Symlinks that now lead to the restored copy: {links.repointed:,}",
        ]
    for title, found in (
        ("Symlinks that lead outside the Project, left as they are", links.outside),
        (
            "Committed symlinks that lead to the Project's old place, left as they are",
            links.committed,
        ),
        (
            "Relative symlinks to a checkout that is in another place now, left as "
            "they are",
            links.broken,
        ),
    ):
        items = [
            f"{_path(path)} -> {display_path(target)}" for path, target in found.items()
        ]
        lines += _section(title, items)
    return lines


def _saved_notices(manifest: Manifest) -> list[str]:
    """What the run that made the Archive had to say."""
    title = "Problems from when it was saved, which leave the Archive incomplete"
    return [
        *_section("Notes from when it was saved", map(_notice, manifest.notes)),
        *_section(title, map(_notice, manifest.problems)),
    ]


def _notice(notice: SavedNotice) -> str:
    where = "/".join(filter(None, (notice.checkout, notice.path)))
    return f"{display_path(where)}: {notice.message}" if where else notice.message


def _section(title: str, found: Iterable[str], *, whole: bool = False) -> list[str]:
    items = ["  " + printable(item).replace("\n", "\n    ") for item in found]
    if len(items) > _MAX_ITEMS and not whole:
        items = [*items[:_MAX_ITEMS], f"  and {len(items) - _MAX_ITEMS:,} more"]
    return ["", f"{title}:", *items] if items else []


def _path(path: Path) -> str:
    return display_path(str(path))
