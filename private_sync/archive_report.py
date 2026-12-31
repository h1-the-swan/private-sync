"""Render what `verify`, `restore` and `compare` found as text for people.

Most of it comes from the Archive, so everything is made printable first.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from private_sync.backup_record import NOT_INCLUDED
from private_sync.compare import Comparison, RepositoryComparison
from private_sync.compare_commits import MissingRef
from private_sync.compare_files import Difference, Status
from private_sync.equal_problems import (
    Problem,
    describe_problems,
    problem_of_project,
)
from private_sync.git_settings import is_harmless_url
from private_sync.grouped_paths import group_paths
from private_sync.manifest_reader import Manifest, SavedCheckout, SavedNotice
from private_sync.missing_content import for_people
from private_sync.paths import display_path, printable, shell_word
from private_sync.plan import (
    CONFIG_UNUSABLE,
    NOTHING_TO_SAVE,
    ONLY_UNPUSHED,
    SETTING_UNUSED,
    UNUSED_IGNORE_FILE,
)
from private_sync.project import MOVED_WORKTREE
from private_sync.quantities import count, format_date, format_size, format_time
from private_sync.rebuild import BaseMissing
from private_sync.restore import Restoration, RestoredRepository
from private_sync.restore_files import RestoredFiles
from private_sync.saved_state import Operation
from private_sync.state_restorer import HOW_TO_TURN_ON, LEFTOVERS
from private_sync.verify import Verification

_MAX_ITEMS = 20
# Notes that don't mean that something of the Project is missing in the Archive. Any
# other may do so, also one from another version. A restore that lacks what is on a
# remote has a problem of its own.
_HARMLESS_NOTES = frozenset(
    {
        CONFIG_UNUSABLE,
        MOVED_WORKTREE,
        NOTHING_TO_SAVE,
        ONLY_UNPUSHED,
        SETTING_UNUSED,
        UNUSED_IGNORE_FILE,
    }
)
# How many files or directories `compare` lists for a Layer.
_MAX_DIFFERENCES = 50
_MAX_EXAMPLES = 3
_MAX_SUBJECT = 100


def render_verification(verification: Verification) -> str:
    manifest = verification.manifest
    is_checked = manifest.includes_history and verification.base_missing is None
    history = ", and git accepts the history" if is_checked else ""
    lines = [
        f"Intact: every file matches its checksum{history}",
        *_facts(manifest),
        "This shows that the Archive is whole. It can't show who made it.",
    ]
    if verification.base_missing is not None:
        title = "Not checked: the history, which needs commits from a remote"
        missing = verification.base_missing
        lines += _missing_base(title, manifest, missing, needs_directory=False)
    title = "Objects that are whole, but break a rule of git's format"
    lines += _section(title, verification.odd_objects)
    lines += _in_progress("In progress when it was saved", verification.in_progress)
    title = (
        "Nested repositories that a restore can't complete without their remote, or "
        "another clone"
    )
    lines += _section(title, map(_remotes_of, verification.need_remotes))
    lines += _saved_notices(manifest)
    lines += _problems_now("Problems that a restore would have", verification.problems)
    return "\n".join(lines) + "\n"


def render_restoration(restoration: Restoration) -> str:
    manifest = restoration.manifest
    lines = [
        *_completeness(restoration),
        f"Restored: {_path(restoration.root)}",
        *_facts(manifest),
    ]
    lines += _section("Linked worktrees", _restored_worktrees(restoration), whole=True)
    lines += _section(
        "Checkouts that aren't in the Archive",
        [_absent(item) for item in manifest.checkouts if not item.is_included],
    )
    lines += _section(
        "Checkouts of nested repositories that aren't in their place in the Project",
        [
            f"{display_path(directory)}: {_path(place)}"
            for directory, place in sorted(restoration.misplaced.items())
        ],
        whole=True,
    )
    beside = [
        it
        for it in restoration.nested
        if it.root.parent == restoration.destination
        and not any(
            item.is_included and item.worktree is None for item in it.manifest.checkouts
        )
    ]
    lines += _section(
        "Nested repositories without a checkout, which are beside the Project now",
        [f"{display_path(it.manifest.path)}: {_path(it.root)}" for it in beside],
        whole=True,
    )
    if restoration.base_missing is not None:
        title = "Not restored: the history, and files without changes"
        missing = restoration.base_missing
        lines += _missing_base(title, manifest, missing, needs_directory=True)
    elif manifest.is_repository and not manifest.includes_history:
        if manifest.git_copy is None:
            title = (
                "The Archive has no git history, so these hold only the saved files. "
                "Put them over a checkout of"
            )
            lines += _section(title, _commits(restoration))
    lines += _in_progress(
        "In progress, and ready to be continued",
        {
            _path(repository.places[directory]): found
            for repository in (restoration, *restoration.nested)
            for directory, found in repository.in_progress.items()
            if directory in repository.places
        },
    )
    lines += _leftovers(restoration)
    for repository in (restoration, *restoration.nested):
        lines += _set_aside(repository)
    title = "Settings that were saved without a password or token"
    lines += _section(title, _without_secrets(restoration, of_copy=False))
    title = "Saved without a password or token, or not at all"
    lines += _section(title, _without_secrets(restoration, of_copy=True))
    lines += _section(
        "Commits of worktrees that weren't restored, which had no branch",
        _kept(restoration, lambda repository: repository.kept_refs),
    )
    lines += _section(
        "Trees and other objects from worktrees that weren't restored",
        _kept(restoration, lambda repository: repository.kept_work),
    )
    lines += _incomplete(restoration)
    lines += _links(restoration)
    lines += _saved_notices(manifest)
    lines += _problems_now("Problems while restoring", restoration.all_problems)
    return "\n".join(lines) + "\n"


def _completeness(restoration: Restoration) -> list[str]:
    """Says that the exit code is only about nested repositories, if that is so."""
    if not (restoration.has_problems and restoration.is_project_restored):
        return []
    line = "Everything that the Archive has of the Project itself is restored."
    if _has_whole_project(restoration.manifest):
        line = "The Project itself is complete."
    number = len(restoration.incomplete_nested)
    if number == 1:
        line += " 1 nested repository still needs its remote."
    elif number:
        line += f" {number:,} nested repositories still need their remotes."
    lines = [line]
    if restoration.manifest.problems or restoration.all_problems:
        lines.append("The problems listed below concern only nested repositories.")
    return lines


def _has_whole_project(manifest: Manifest) -> bool:
    """Whether nothing of the Project was left out or lacking that an Archive can have,
    although that was no problem."""
    git = manifest.git
    notes = manifest.own_notices(manifest.notes)
    return (
        not manifest.layers_left_out
        and all(checkout.is_included for checkout in manifest.checkouts)
        and not (git is not None and git.is_incomplete)
        and all(note.code in _HARMLESS_NOTES for note in notes)
    )


def _without_secrets(restoration: Restoration, *, of_copy: bool) -> list[str]:
    items = []
    for repository in (restoration, *restoration.nested):
        manifest = repository.manifest
        source = manifest.git_copy if of_copy else manifest.git
        if source is not None and (of_copy or manifest.includes_history):
            where = _of_nested(repository)
            items += [where + display_path(name) for name in source.without_secrets]
    return items


def _kept(
    restoration: Restoration, read: Callable[[RestoredRepository], dict[str, str]]
) -> list[str]:
    return [
        f"{_of_nested(repository)}{name}: {display_path(of)}"
        for repository in (restoration, *restoration.nested)
        for name, of in read(repository).items()
    ]


def _of_nested(repository: RestoredRepository) -> str:
    """The start of a line about a nested repository."""
    return f"{_path(repository.root)}: " if repository.manifest.directory else ""


def _incomplete(restoration: Restoration) -> list[str]:
    """What nested repositories lack, and how to get it."""
    found = restoration.incomplete_nested
    if not found or restoration.script is None:
        return []
    items = []
    for repository in found:
        assert repository.incomplete is not None
        lacking = [path for it in repository.incomplete.missing for path in it.paths]
        files = f". Lacks {count(len(lacking), 'file')}" if lacking else ""
        items.append(f"{_remotes_of(repository.manifest, repository.root)}{files}")
    lines = _section(
        "Not complete: nested repositories without the commits and unchanged files "
        "that were on their remote",
        items,
    )
    first = found[0].incomplete
    assert first is not None
    return [
        *lines,
        "",
        "This gets the rest from the remotes, which must still have those commits. It "
        "needs git 2.36",
        "or later:",
        f"  {for_people(['sh', str(restoration.script)])}",
        "Until then, git shows these files as deleted and can't commit.",
        "It runs:" if len(found) == 1 else "For the first of them, it runs:",
        *(f"  {for_people(command)}" for command in first.commands),
        "Without the remotes, run this again for a new directory, with --history-from "
        "and the path of",
        "another clone, or of a directory with clones.",
    ]


def _remotes_of(manifest: Manifest, place: Path | None = None) -> str:
    """The remotes of a nested repository that has less than all without them."""
    git = manifest.git
    names = git.promisors if git is not None else []
    remotes = ", ".join(
        f"{display_path(name)} ({display_path(git.remotes.get(name, ''))})"
        for name in names
    )
    return f"{display_path(str(place or manifest.path))}: {remotes}"


def render_restored_files(restored: RestoredFiles) -> str:
    manifest = restored.manifest
    links = [
        f"{display_path(path)} -> {display_path(target)}"
        for path, target in restored.symlinks.items()
    ]
    lines = [
        f"Restored: {count(len(restored.paths), 'file')}, "
        f"{format_size(restored.size)}, to {_path(restored.destination)}",
        *_origin(manifest),
        *_section("Symlinks, left as they are", links),
        *_saved_notices(manifest),
        *_problems_now("Problems while restoring", restored.problems),
    ]
    return "\n".join(lines) + "\n"


def _missing_base(
    title: str, manifest: Manifest, missing: BaseMissing, *, needs_directory: bool
) -> list[str]:
    """How to get the commits that an Archive with only unpushed ones builds on."""
    remotes = manifest.git.remotes if manifest.git is not None else {}
    lines = ["The Archive has only the commits that were on no remote."]
    if missing.reason is not None:
        lines.append(display_path(missing.reason))
    lines.append(f"It builds on {count(len(missing.commits), 'commit')} from a remote")
    lines += [f"  {commit}" for commit in missing.commits[:_MAX_ITEMS]]
    if len(missing.commits) > _MAX_ITEMS:
        lines.append(f"  and {len(missing.commits) - _MAX_ITEMS:,} more")
    again = "Clone the remote, and run this again with --history-from base.git"
    lines.append(f"{again} and a new directory" if needs_directory else again)
    lines += [
        f"  git clone --mirror -- {shell_word(url)} base.git"
        for _, url in sorted(remotes.items())
        if is_harmless_url(url)
    ]
    lines.append(
        "Any other clone with these commits will do. If the remote has removed a "
        "branch, it may still give a commit to `git fetch origin COMMIT`"
    )
    return _section(title, lines, whole=True)


def _origin(manifest: Manifest) -> list[str]:
    line = (
        f"Project: {display_path(manifest.path)}, saved {manifest.created} on the "
        f"Machine {display_path(manifest.machine)}"
    )
    return [printable(line)]


def _facts(manifest: Manifest) -> list[str]:
    size = sum(file.size for file in manifest.files.values())
    lines = [*_origin(manifest), f"Layers: {', '.join(manifest.layers)}"]
    if manifest.layers_left_out:
        lines.append(f"Left out: {', '.join(manifest.layers_left_out)}")
    lines.append(f"Files: {len(manifest.files):,}, {format_size(size)}")
    if manifest.includes_history and manifest.git is not None:
        lines.append(f"Branches, tags and other refs: {len(manifest.git.refs):,}")
        if manifest.git.stashes:
            lines.append(f"Stashes: {len(manifest.git.stashes):,}")
    if manifest.nested:
        lines.append(f"Nested repositories: {len(manifest.nested):,}")
    if manifest.git_copy is not None:
        lines.append(
            f"{display_path(manifest.path)}: git couldn't use the repository when it "
            "was saved, so the Archive has a copy of its git directory: "
            f"{manifest.git_copy.reason}"
        )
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


def _leftovers(restoration: Restoration) -> list[str]:
    """Where the rest of each copied git directory is, by the repository."""
    items = []
    for repository in (restoration, *restoration.nested):
        set_aside = repository.set_aside
        if set_aside.leftovers is not None and set_aside.directory is not None:
            place = _path(set_aside.directory / LEFTOVERS)
            items.append(f"{_path(repository.root)}: {place}")
    title = "What is left of git directories that git couldn't use, by repository"
    return _section(title, items, whole=True)


def _set_aside(repository: RestoredRepository) -> list[str]:
    set_aside = repository.set_aside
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
    if not items:
        return []
    return [
        *_section(
            f"{_of_nested(repository)}Not in effect, because these can make git run "
            "programs",
            items,
            whole=True,
        ),
        "",
        f"They are in {_path(set_aside.directory)}.",
        "An Archive can't show who made it, so read them first. These commands, which "
        "are also",
        f"in {HOW_TO_TURN_ON} there, turn on everything of one kind:",
        *(f"  {command}" for command in set_aside.commands),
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
    for repository in (restoration, *restoration.nested):
        for checkout in repository.manifest.checkouts:
            place = repository.places.get(checkout.directory)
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
    sections = {
        "Notes from when it was saved": manifest.notes,
        "Problems from when it was saved, which leave the Archive incomplete": (
            manifest.problems
        ),
    }
    listed = f"{NOT_INCLUDED} in the Archive"
    lines = []
    for title, notices in sections.items():
        problems = _from_notices(manifest, notices)
        items = describe_problems(problems, all_listed_in=listed)
        lines += _section(title, items, whole=True)
    return lines


def _from_notices(manifest: Manifest, notices: Iterable[SavedNotice]) -> list[Problem]:
    """The notices of an Archive, which may be from a version with other messages."""
    roots = {item.directory: item.path for item in manifest.checkouts}
    is_copied = manifest.git_copy is not None
    found = []
    for notice in notices:
        code, message = notice.code, notice.message
        where = "/".join(filter(None, (notice.checkout, notice.path)))
        if where:
            root = roots.get(notice.checkout or "")
            path = "/".join(filter(None, (root, notice.path))) if root else ""
            found.append(Problem(message, display_path(where), path, code))
        else:
            root = Path(manifest.path)
            found.append(problem_of_project(code, message, root, is_copied=is_copied))
    return found


def _problems_now(title: str, problems: Iterable[Problem]) -> list[str]:
    """What this run found. Nothing else has a list of it."""
    items = describe_problems(problems)
    return _section(title, items, whole=True)


def _section(title: str, found: Iterable[str], *, whole: bool = False) -> list[str]:
    items = ["  " + printable(item).replace("\n", "\n    ") for item in found]
    if len(items) > _MAX_ITEMS and not whole:
        items = [*items[:_MAX_ITEMS], f"  and {len(items) - _MAX_ITEMS:,} more"]
    return ["", f"{title}:", *items] if items else []


def _path(path: Path) -> str:
    return display_path(str(path))


# What `compare` found.


def render_comparison(comparison: Comparison) -> str:
    manifest = comparison.manifest
    lines = [
        f"Compared with: {_path(comparison.project.root)}",
        *_facts(manifest),
        *_warnings(comparison),
        *_section(
            "Checkouts that aren't in the Archive",
            [_absent(item) for item in manifest.checkouts if not item.is_included],
        ),
    ]
    found = _missing_history(comparison)
    not_here = [
        nested
        for nested in comparison.nested
        if not nested.project.is_repository and nested.manifest.has_content
    ]
    in_nested = {
        checkout.directory
        for nested in comparison.nested
        for checkout in nested.manifest.checkouts
    }
    absent = [path for path in comparison.files.absent if path not in in_nested]
    found += _section(
        "Checkouts that aren't here, so that all of their files count as missing",
        map(display_path, absent),
    )
    found += _section(
        "Nested repositories that aren't here. Only what was on no remote is compared",
        [_describe_absent(nested.manifest) for nested in not_here],
    )
    for nested in comparison.nested:
        found += _missing_history(nested)
    unsaved = group_paths([it.path for it in comparison.unsaved], _MAX_DIFFERENCES)
    private = group_paths([it.path for it in comparison.private], _MAX_DIFFERENCES)
    by_path = {item.path: item for item in comparison.files.differences}
    for title, groups in (("Unsaved edits", unsaved), ("Private files", private)):
        items = [
            _difference(name, [by_path[path] for path in paths])
            for name, paths in groups.items()
        ]
        title = f"{title} that are missing or different here"
        found += _section(title, items, whole=True)
    repositories = [comparison, *comparison.nested]
    for repository in repositories:
        found += _on_remote(repository)
    if not found and not comparison.history.base_missing:
        found = ["", "Nothing that is compared is missing or different here."]
    lines += found
    lines += _others(comparison)
    if unsaved or private:
        lines += _restore_command(comparison, sorted({*unsaved, *private}))
    histories = [repository.history for repository in repositories]
    if any(it.refs or it.stashes or it.staged for it in histories):
        lines += [
            "",
            "Commits, stashes and staged content need a full restore. `git fetch` can "
            "then bring them",
            "here from the restored copy. The section Compare in the README has the "
            "commands.",
        ]
    unreadable = [
        Problem(reason, _path(path), str(path))
        for path, reason in comparison.files.unreadable.items()
    ]
    lines += _problems_now(
        "Files here that can't be read, so they aren't compared", unreadable
    )
    lines += _saved_notices(manifest)
    return "\n".join(lines) + "\n"


def _on_remote(comparison: RepositoryComparison) -> list[str]:
    """Refs that an Archive with only unpushed commits just names."""
    return _section(
        f"{_where(comparison.manifest)}Commits that are missing here, but were on a "
        "remote. `git fetch` may get them",
        [
            f"{display_path(name)}: {commit}"
            for name, commit in comparison.history.on_remote.items()
        ],
    )


def _warnings(comparison: Comparison) -> list[str]:
    manifest, project = comparison.manifest, comparison.project
    history = comparison.history
    lines = []
    if manifest.is_repository and not project.is_repository:
        lines.append("There is no git repository here, so every commit is missing.")
    elif project.is_repository and not manifest.is_repository:
        lines.append("The Archive is of a plain directory, so it has no commits.")
    elif history.is_unrelated and history.not_saved:
        lines.append(
            "None of the commits that the Archive names is here. This may be a "
            "different Project."
        )
    elif history.is_unrelated:
        lines.append(
            "No commit in the Archive is here. This seems to be a different Project, "
            "or one with a new history."
        )
    if history.base_missing:
        lines += _section(
            "The Archive has only the commits that were on no remote, and what they "
            "build on isn't here. Until `git fetch` brings it, its commits can't be "
            "listed",
            history.base_missing,
        )
    if manifest.is_repository and not (manifest.includes_history or manifest.git_copy):
        lines.append(
            "The Archive was made without its git history, so its commits can't be "
            "listed."
        )
    if history.is_shallow:
        lines.append(
            "The Project here is a shallow clone. Older commits that it lacks can "
            "count as missing."
        )
    if history.stash_error is not None:
        lines.append(_OLDER_STASHES.format(history.stash_error))
    limits = [] if manifest.git_copy is None else _limits_of_copy(comparison)
    for nested in comparison.nested:
        limits += _limits_of_nested(nested)
    lines += describe_problems(limits)
    return ["", *(line.replace("\n", "\n  ") for line in lines)] if lines else []


_OLDER_STASHES = "Older stashes here can count as missing, because {}."


def _limits_of_nested(nested: RepositoryComparison) -> list[Problem]:
    history, path = nested.history, nested.manifest.path
    limits = [] if nested.manifest.git_copy is None else _limits_of_copy(nested)
    messages = []
    if history.is_unrelated:
        messages.append(
            "No commit in the Archive is here. The one here may be another repository."
        )
    if history.is_shallow and history.commits:
        messages.append(
            "The repository here is a shallow clone. Older commits that it lacks can "
            "count as missing."
        )
    if history.stash_error is not None:
        messages.append(_OLDER_STASHES.format(history.stash_error))
    return limits + [Problem(it, display_path(path), path) for it in messages]


def _limits_of_copy(comparison: RepositoryComparison) -> list[Problem]:
    """What can't be compared of a repository that git couldn't use."""
    path, damage = comparison.manifest.path, comparison.history.damage
    messages = [
        "Staged content isn't compared, because git couldn't use the repository when "
        "it was saved."
    ]
    if damage is not None:
        messages.append(f"Commits can't be compared: {damage}")
    return [Problem(it, display_path(path), path) for it in messages]


def _where(manifest: Manifest) -> str:
    """The start of a line about a nested repository of an Archive."""
    return f"{display_path(manifest.path)}: " if manifest.directory else ""


def _describe_absent(manifest: Manifest) -> str:
    urls = manifest.git.remotes.values() if manifest.git is not None else []
    remotes = f". Remotes: {', '.join(map(display_path, urls))}" if urls else ""
    return f"{display_path(manifest.path)}{remotes}"


def _missing_history(comparison: RepositoryComparison) -> list[str]:
    history, where = comparison.history, _where(comparison.manifest)
    refs = [_missing_ref(ref) for ref in history.refs]
    if history.more_refs:
        refs.append(f"and {history.more_refs:,} more, with older commits")
    title = f"{where}Commits that are missing here ({history.commits:,} in all)"
    lines = _section(title, refs, whole=True)
    if history.only_remote:
        lines += [
            "",
            f"{where}Commits missing here that only remote-tracking branches had: "
            f"{history.only_remote:,}. `git fetch` may get them.",
        ]
    lines += _section(
        f"{where}Stashes that are missing here",
        [
            f"stash@{{{number}}}: {format_date(int(stash.date.split()[0]))} "
            f"{_shortened(stash.message)}"
            for number, stash in history.stashes.items()
        ],
    )
    lines += _section(
        f"{where}Staged content that is nowhere here, and in none of the files or "
        "commits listed",
        map(display_path, history.staged),
    )
    lines += _section(
        f"{where}At commits that aren't here, and that the Archive doesn't have either",
        [f"{display_path(name)}: {of}" for name, of in history.not_saved.items()],
    )
    return lines


def _missing_ref(ref: MissingRef) -> str:
    commits = count(ref.commits, "commit")
    pushed = ref.commits - ref.unpushed
    if not ref.unpushed:
        commits += ", on a remote when the Archive was made"
    elif pushed:
        commits += f", {pushed:,} of them on a remote when the Archive was made"
    lines = [f"{display_path(ref.name)}: {commits}"]
    lines += [f"{format_date(it.time)} {_shortened(it.subject)}" for it in ref.newest]
    if ref.newest and ref.commits > len(ref.newest):
        lines.append(f"and {ref.commits - len(ref.newest):,} more")
    return "\n".join(lines)


def _shortened(text: str) -> str:
    return text if len(text) <= _MAX_SUBJECT else f"{text[:_MAX_SUBJECT]}..."


def _difference(name: str, items: Sequence[Difference]) -> str:
    """Describe one file, or all those in a directory."""
    if not name.endswith("/"):
        return f"{display_path(name)}: {_status(items[0])}"
    counts = Counter(item.status for item in items)
    missing = counts.pop(Status.MISSING, 0)
    newer = counts[Status.NEWER_THERE]
    parts = [f"{missing:,} missing"] if missing else []
    if different := counts.total():
        parts.append(f"{different:,} different ({newer:,} newer in the Archive)")
    newest = sorted(items, key=lambda item: (-item.there, item.path))[:_MAX_EXAMPLES]
    examples = ", ".join(display_path(item.path.removeprefix(name)) for item in newest)
    size = format_size(sum(item.size for item in items))
    return (
        f"{display_path(name)}: {count(len(items), 'file')}, {size}: "
        f"{', '.join(parts)}\n"
        f"newest: {examples}"
    )


def _status(item: Difference) -> str:
    there = _time(item.there)
    if item.status is Status.MISSING:
        return f"missing ({format_size(item.size)}, {there})"
    if item.status is Status.EXECUTABLE_THERE:
        return "same content, but executable only in the Archive"
    if item.status is Status.EXECUTABLE_HERE:
        return "same content, but executable only here"
    here = "committed before that" if item.here is None else _time(item.here)
    which = {
        Status.NEWER_THERE: "newer in the Archive",
        Status.NEWER_HERE: "newer here",
        Status.SAME_TIME: "from the same time",
    }[item.status]
    return f"different, {which} ({there}, here {here})"


def _others(comparison: Comparison) -> list[str]:
    """Count what is in the later Layers, which would hide the rest if listed."""
    by_layer: dict[str, list[Difference]] = {}
    for item in comparison.others:
        by_layer.setdefault(item.layer, []).append(item)
    items = []
    for layer, found in by_layer.items():
        # The first entries below the Checkouts, those with the most content first.
        sizes: Counter[str] = Counter()
        for item in found:
            parts = item.path.split("/")
            depth = 2 if parts[0] == "main" else 3
            name = "/".join(parts[:depth]) + "/" * (len(parts) > depth)
            sizes[name] += item.size
        largest = [name for name, _ in sizes.most_common(_MAX_EXAMPLES)]
        names = ", ".join(map(display_path, largest))
        if len(sizes) > len(largest):
            names += f" and {len(sizes) - len(largest):,} more"
        size = format_size(sum(item.size for item in found))
        items.append(f"{layer}: {count(len(found), 'file')}, {size}, in {names}")
    title = "Also missing or different, in Layers that aren't listed"
    return _section(title, items)


def _restore_command(comparison: Comparison, names: list[str]) -> list[str]:
    root = comparison.project.root
    number, new = 1, f"{root}-from-archive"
    while os.path.lexists(new):
        number += 1
        new = f"{root}-from-archive-{number}"
    words = [f"private-sync restore {_word(comparison.archive)} {shell_word(new)}"]
    lines = [
        "",
        "This unpacks the listed files into a new directory, and changes nothing here. "
        "Of a",
        "directory, it unpacks everything that the Archive has:",
    ]
    key = comparison.private_key_file
    if key is not None and key.is_file():
        words.append(f"--key {_word(key)}")
    elif key is not None:
        words.append("--key KEY-FILE")
        lines[-1] = f"{lines[-1][:-1]}. Put your key file for KEY-FILE:"
    words += [f"--only {shell_word(name)}" for name in names]
    return [*lines, "", "  " + " \\\n    ".join(words)]


def _word(path: Path) -> str:
    return shell_word(os.path.abspath(path))


def _time(nanoseconds: int) -> str:
    return format_time(nanoseconds // 10**9, "%Y-%m-%d %H:%M:%S")
