"""Render what `verify` and `restore` found as text for people.

Most of it comes from the Archive, so everything is made printable first.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

from private_sync.manifest_reader import Manifest, SavedCheckout, SavedNotice
from private_sync.paths import display_path, printable
from private_sync.report import format_size
from private_sync.restore import Restoration
from private_sync.saved_state import Operation
from private_sync.state_restorer import HOW_TO_TURN_ON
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
    lines += _in_progress("In progress when it was saved", verification.in_progress)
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
        lines += _in_progress(
            "In progress, and ready to be continued",
            {
                _path(restoration.places[directory]): found
                for directory, found in restoration.in_progress.items()
                if directory in restoration.places
            },
        )
        lines += _set_aside(restoration)
        if manifest.git is not None:
            title = "Settings that were saved without a password or token"
            lines += _section(title, map(display_path, manifest.git.without_secrets))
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
    lines += _section(
        "Trees and other objects from worktrees that weren't restored",
        [f"{name}: {of}" for name, of in restoration.kept_work.items()],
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
        if manifest.git.stashes:
            lines.append(f"Stashes: {len(manifest.git.stashes):,}")
    return [printable(line) for line in lines]


def _in_progress(title: str, found: Mapping[str, list[Operation]]) -> list[str]:
    """What git has begun, and the programs it runs if the user continues it."""
    items = []
    for place, begun in found.items():
        for operation in begun:
            item = f"{place}: {operation.name}"
            if operation.programs:
                item += ". Continuing it runs these programs from the Archive:"
                shown = operation.programs[:_MAX_ITEMS]
                item += "".join(f"\n{line}" for line in shown)
                if len(operation.programs) > len(shown):
                    item += f"\nand {len(operation.programs) - len(shown):,} more"
            items.append(item)
    return _section(title, items)


def _set_aside(restoration: Restoration) -> list[str]:
    set_aside = restoration.set_aside
    if not set_aside or set_aside.directory is None:
        return []
    items = [
        f"git setting {display_path(setting.key)}" for setting in set_aside.settings
    ]
    items += [
        f"git setting {display_path(setting.key)}, in {display_path(name)}"
        for name, settings in set_aside.worktree_settings.values()
        for setting in settings
    ]
    items += [f"hook {display_path(name)}" for name in set_aside.hooks]
    if set_aside.has_attributes:
        items.append("info/attributes, which chooses programs for some files")
    return [
        *_section(
            "Not in effect, because these can make git run programs", items, whole=True
        ),
        "",
        f"They are in {_path(set_aside.directory)}.",
        "An Archive can't show who made it, so read them first. These commands, which "
        "are also",
        f"in {HOW_TO_TURN_ON} there, turn on everything of one kind:",
        *(f"  {printable(command)}" for command in set_aside.commands),
    ]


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
