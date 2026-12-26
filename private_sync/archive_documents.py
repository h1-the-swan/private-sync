"""Write the documents in an Archive that explain it to people."""

from __future__ import annotations

import shlex
from collections.abc import Iterable, Iterator

from private_sync.backup_record import Backup, checkout_directory
from private_sync.checkout import CheckoutScan, Notice
from private_sync.git_history import GitRecord, Head
from private_sync.layers import HISTORY, Assignment, Layer
from private_sync.paths import display_path
from private_sync.report import format_size

# Where the commands in RESTORE.md put the repository and its linked worktrees.
_RESTORED = "restored"
_RESTORED_WORKTREES = "restored-worktrees"


def restore_document(backup: Backup) -> str:
    project = backup.plan.project
    lines = [
        f"# Restore {display_path(project.root.name)}",
        "",
        f"An Archive of {display_path(str(project.root))} on the Machine "
        f"{display_path(backup.machine)}, made on "
        f"{backup.created:%Y-%m-%d at %H:%M:%S} UTC. It has the Layers up to and "
        f"including `{backup.cut_off.name}`: "
        f"{', '.join(layer.name for layer in backup.layers)}.",
        "",
        "`NOT-INCLUDED.md` lists what is missing. `manifest.json` has the Layer and "
        "checksum of every file.",
        "",
        "If private-sync is installed, `private-sync restore ARCHIVE DIRECTORY --key "
        "PRIVATE-KEY-FILE` does all of this, and puts the worktrees in places like the "
        "ones they had.",
        "",
        "The commands below need `git` and `tar`. Run them in the directory that this "
        "file is in, in this order. They only add new directories to it.",
        "",
    ]
    if not project.is_repository:
        lines += [
            "## The files",
            "",
            f"`main/` has the files. This copies them to `{_RESTORED}/`:",
            "",
            *_commands([f"mkdir {_RESTORED}", *_copy_files("main", _RESTORED)]),
        ]
    elif not backup.includes_history or backup.git is None:
        lines += _files_without_history(backup)
    else:
        lines += _repository(backup, backup.git)
        lines += _worktrees(backup, backup.git)
    return _document(lines)


def _files_without_history(backup: Backup) -> list[str]:
    lines = [
        "## The files",
        "",
        "This Archive has no git history. Put these files over a checkout of the "
        "commit they belong to:",
        "",
    ]
    for scan in backup.plan.checkouts:
        directory = checkout_directory(scan.worktree)
        head = _head_of(backup.git, scan.worktree) if backup.git else None
        belongs_to = f": {_describe_head(head)}" if head else ""
        lines.append(f"- {display_path(directory)}/{belongs_to}")
    return lines


def _repository(backup: Backup, git: GitRecord) -> list[str]:
    is_bare = backup.plan.project.is_bare
    what = "bare repository" if is_bare else "main checkout"
    commands = []
    if backup.bundle is not None:
        commands += [
            "git clone --quiet --mirror --origin origin git/history.bundle "
            f"{_RESTORED}/.git",
            f"cd {_RESTORED}",
            "git config --remove-section remote.origin",
        ]
    else:
        commands += [
            f"git init --quiet --bare --object-format={git.object_format} "
            f"{_RESTORED}/.git",
            f"cd {_RESTORED}",
        ]
    if git.head.branch is not None:
        commands.append(_command("git", "symbolic-ref", "HEAD", git.head.branch))
    else:
        commands.append(f"git update-ref --no-deref HEAD {git.head.commit}")
    for name, target in sorted(git.symbolic_refs.items()):
        commands.append(_command("git", "symbolic-ref", name, target))
    for name, url in sorted(git.remotes.items()):
        commands.append(_command("git", "remote", "add", "--", name, url))
    if git.head.saved_as is not None:
        commands.append(_command("git", "update-ref", "-d", git.head.saved_as))
    if not is_bare:
        commands.append("git config core.bare false")
        if git.head.commit is not None:
            commands.append("git reset --quiet --hard")
    commands.append("cd ..")
    if any(scan.worktree is None for scan in backup.plan.checkouts):
        commands += _copy_files("main", _RESTORED)

    lines = [
        f"## The history and the {what}",
        "",
        (
            "`git/history.bundle` has all branches and tags."
            if backup.bundle is not None
            else "The repository has no commits."
        ),
        f"This makes the {what} in `{_RESTORED}/`"
        + ("" if is_bare else " and puts the saved files over it")
        + ":",
        "",
        *_commands(commands),
        "",
        "Files that were deleted but not committed come back, because the Archive "
        "doesn't record them yet.",
    ]
    if git.remotes:
        lines += [
            "",
            "The URLs of the remotes have no passwords or tokens. git asks for them "
            "when it needs them.",
        ]
    return [*lines, ""]


def _worktrees(backup: Backup, git: GitRecord) -> list[str]:
    scans = [scan for scan in backup.plan.checkouts if scan.worktree is not None]
    commands: list[str] = []
    for scan in scans:
        head = _head_of(git, scan.worktree)
        place = f"{_RESTORED_WORKTREES}/{scan.worktree}"
        add = ["git", "-C", _RESTORED, "worktree", "add", "--quiet", "--force"]
        if head.commit is None:
            branch = (head.branch or "").removeprefix("refs/heads/")
            commands += [
                "# Needs git 2.42 or later, because this branch has no commits.",
                _command(*add, "--orphan", "-b", branch, f"../{place}"),
            ]
        elif head.branch is None:
            commands.append(_command(*add, "--detach", f"../{place}", head.commit))
            if head.saved_as is not None:  # The new HEAD takes its place.
                commands.append(
                    _command("git", "-C", _RESTORED, "update-ref", "-d", head.saved_as)
                )
        else:
            branch = head.branch.removeprefix("refs/heads/")
            commands.append(_command(*add, f"../{place}", branch))
        commands += _copy_files(checkout_directory(scan.worktree), place)
    lines: list[str] = []
    if scans:
        lines += ["## The linked worktrees", "", "They were in these places:", ""]
        lines += [
            f"- {display_path(scan.worktree or '')}: {display_path(str(scan.root))}, "
            f"{_describe_head(_head_of(git, scan.worktree))}"
            for scan in scans
        ]
        lines += ["", f"This makes them in `{_RESTORED_WORKTREES}/`:", ""]
        lines += [*_commands(commands), ""]
    others = set(git.worktree_heads) - {scan.worktree for scan in scans}
    kept = [
        f"- {git.worktree_heads[name].saved_as}: {display_path(name)}"
        for name in sorted(others)
        if git.worktree_heads[name].saved_as is not None
    ]
    if kept:
        lines += ["## Commits of worktrees that aren't here", ""]
        lines += ["These worktrees had no branch. The history has their commits as:"]
        lines += ["", *kept]
    return lines


def _copy_files(source: str, destination: str) -> list[str]:
    # Unlike `cp`, `tar` replaces a symlink and doesn't write to where it leads.
    source, destination = shlex.quote(source), shlex.quote(destination)
    return [f"tar -cf - -C {source} . | tar -xpf - -C {destination}"]


def _head_of(git: GitRecord, worktree: str | None) -> Head:
    return git.head if worktree is None else git.worktree_heads[worktree]


def _describe_head(head: Head) -> str:
    if head.branch is None:
        return f"no branch, at commit {head.commit}"
    branch = f"branch {display_path(head.branch.removeprefix('refs/heads/'))}"
    return f"{branch}, at commit {head.commit}" if head.commit else branch


def _command(*words: str) -> str:
    return shlex.join(words)


def _commands(commands: list[str]) -> list[str]:
    return ["```sh", *commands, "```"]


def not_included_document(backup: Backup) -> str:
    project = backup.plan.project
    lines = [
        "# Not in this Archive",
        "",
        f"The Cut-off is `{backup.cut_off.name}`. Directories below are named as in "
        "the Archive, where `main/` is the main checkout.",
    ]
    for layer in backup.layers_left_out:
        lines += ["", f"## Layer left out: {layer.name}", "", *_left_out(backup, layer)]
    if project.is_repository:
        lines += ["", "## Git state that isn't saved", ""]
        if not backup.includes_history:
            lines.append("- the git history, with all branches and tags")
        lines += [
            "- stashes",
            "- staged content that differs from the file on disk, and which files were "
            "staged or deleted",
            "- a merge or rebase in progress",
            "- git's config, hooks, `info/exclude` and `info/attributes`",
            "- commits that no branch, tag or HEAD leads to, such as those that only a "
            "reflog has",
        ]
    left_out = {scan.worktree for scan in backup.plan.checkouts}
    worktrees = [item for item in project.worktrees if item.worktree not in left_out]
    if worktrees:
        lines += ["", "## Linked worktrees left out by `--no-worktrees`", ""]
        lines += [
            f"- {display_path(item.worktree or '')}: {display_path(str(item.path))}"
            for item in worktrees
        ]
    ignored = [
        f"    {_place(scan, path.path)}  ({_reason(backup, path.assignment)})"
        for scan in backup.plan.checkouts
        for path in scan.ignored
    ]
    if ignored:
        lines += [
            "",
            "## Ignored",
            "",
            "A directory is left out whole, apart from files that a Rule brings back "
            "or that the history has.",
            "",
            *ignored,
        ]
    lines += _notices("Problems", backup.plan.problems, backup.problems)
    lines += _notices("Notes", project.notes, backup.notes)
    return _document(lines)


def _left_out(backup: Backup, layer: Layer) -> list[str]:
    lines = [f"{layer.description[0].upper()}{layer.description[1:]}."]
    if layer == HISTORY:
        lines[0] += " It also covers tracked files without changes."
        return lines
    rows = []
    files = size = 0
    for scan in backup.plan.checkouts:
        for path, (number, total) in _grouped(scan, layer).items():
            inside = f"files: {number:,}, " if path.endswith("/") else ""
            rows.append(f"    {_place(scan, path)}  ({inside}{format_size(total)})")
            files += number
            size += total
    lines += ["", f"Files: {files:,}, {format_size(size)} in all."]
    return [*lines, "", *rows] if rows else lines


def _grouped(scan: CheckoutScan, layer: Layer) -> dict[str, tuple[int, int]]:
    """The number and size of a Layer's files, where a directory that holds nothing
    from other Layers stands for all the files in it."""
    mixed = {""}
    for file in scan.files:
        if file.assignment.layer != layer.name:
            mixed.update(_directories(file.path))
    groups: dict[str, tuple[int, int]] = {}
    for file in scan.files:
        if file.assignment.layer == layer.name:
            whole = (path for path in _directories(file.path) if path not in mixed)
            name = next(whole, file.path)
            number, size = groups.get(name, (0, 0))
            groups[name] = (number + 1, size + file.facts.size)
    return groups


def _directories(path: str) -> Iterator[str]:
    """The directories above a path, outermost first, each ending in "/"."""
    return (path[: i + 1] for i, character in enumerate(path) if character == "/")


def _place(scan: CheckoutScan, path: str) -> str:
    return display_path(f"{checkout_directory(scan.worktree)}/{path}")


def _reason(backup: Backup, assignment: Assignment) -> str:
    rule = display_path(assignment.rule or "")
    if assignment.rule_line is None:
        return f"{assignment.reason}: {rule}"
    source = backup.plan.rules.source
    return f"line {assignment.rule_line} of {source}: never {rule}"


def _notices(
    title: str,
    of_project: Iterable[Notice],
    of_checkouts: Iterable[tuple[CheckoutScan, Notice]],
) -> list[str]:
    lines = [f"- {notice.message}" for notice in of_project]
    lines += [
        f"- {_place(scan, notice.path)}: {notice.message}"
        for scan, notice in of_checkouts
    ]
    return ["", f"## {title}", "", *lines] if lines else []


def _document(lines: list[str]) -> str:
    return "\n".join(lines).rstrip("\n") + "\n"
