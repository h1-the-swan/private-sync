"""Write the documents in an Archive that explain it to people."""

from __future__ import annotations

import shlex
from collections.abc import Iterable, Iterator

from private_sync.backup_record import Backup, checkout_directory
from private_sync.checkout import CheckoutScan, Notice
from private_sync.damaged_repository import object_format
from private_sync.git_crypt import saved_keys
from private_sync.git_directory_copy import GitDirectoryCopy
from private_sync.git_history import INDEX, GitRecord, Head
from private_sync.layers import HISTORY, Assignment, Layer
from private_sync.object_files import OBJECTS, PACKED_REFS, SHALLOW
from private_sync.paths import display_path
from private_sync.report import format_size
from private_sync.saved_state import (
    ASSUME_UNCHANGED,
    ATTRIBUTES,
    CONFIG,
    EXCLUDE,
    FILTERED,
    GIT_COPY,
    GIT_CRYPT_KEYS,
    GIT_DIRECTORY,
    HOOKS,
    INDEX_CHANGES,
    INTENT_TO_ADD,
    LFS_CHECKED_OUT,
    LFS_OBJECTS,
    NOT_ON_DISK,
    SKIP_WORKTREE,
    SPARSE_CHECKOUT,
    STATE,
    WORKTREE_CONFIG,
    git_files_directory,
)
from private_sync.state_restorer import STORED_CONTENT
from private_sync.unpushed_history import tracked_remotes

# Where the commands in RESTORE.md put the repository and its linked worktrees.
_RESTORED = "restored"
_MAX_COMMITS = 20
_RESTORED_WORKTREES = "restored-worktrees"
# In a git directory. git doesn't run anything because of these.
_PLAIN_DATA = (
    "HEAD", "index", "logs", OBJECTS, PACKED_REFS, "refs", SHALLOW
)  # fmt: skip
# Keeps git from running filters that the user has set up for all repositories.
_WITHOUT_FILTERS = "GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1"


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
    elif backup.git_copy is not None:
        lines += _damaged_repository(backup, backup.git_copy)
    elif not backup.includes_history or backup.git is None:
        lines += _files_without_history(backup)
    else:
        lines += _repository(backup, backup.git)
        lines += _worktrees(backup, backup.git)
    return _document(lines)


def _damaged_repository(backup: Backup, copy: GitDirectoryCopy) -> list[str]:
    git_directory = backup.plan.project.git_directory
    assert git_directory is not None
    names = {path.removeprefix(f"{GIT_COPY}/").split("/")[0] for path in copy.files}
    commands = []
    if OBJECTS in names:
        commands = [
            f"git init --quiet --bare --object-format={object_format(git_directory)} "
            f"{_RESTORED}/.git",
            "# What git reads as mere data. It is as damaged as it was.",
            *(
                f"cp -R {GIT_COPY}/{name} {_RESTORED}/.git/"
                for name in _PLAIN_DATA
                if name in names
            ),
            f"git --git-dir={_RESTORED}/.git config core.bare false",
        ]
    else:
        commands = [f"mkdir {_RESTORED}"]
    lines = [
        "## The files and the damaged repository",
        "",
        "git couldn't use the repository when this Archive was made, so there is no "
        "bundle of its history. This is what git said:",
        "",
        *(f"    {line}" for line in copy.reason.splitlines()),
        "",
        f"`{GIT_COPY}/` is a copy of the git directory. Look at its config and hooks "
        "before you copy those, because they can make git run programs. "
        "`private-sync restore` leaves out what git can't use and what isn't safe, "
        "which these commands don't:",
        "",
    ]
    for scan in backup.plan.checkouts:
        directory = checkout_directory(scan.worktree)
        place = _RESTORED
        if scan.worktree is not None:
            place = f"{_RESTORED_WORKTREES}/{scan.worktree}"
            commands.append(_command("mkdir", "-p", place))
        commands += _copy_files(directory, place)
    lines += [*_commands(commands), ""]
    if any(scan.worktree is not None for scan in backup.plan.checkouts):
        lines += [
            f"The linked worktrees are then plain directories. `{GIT_COPY}/worktrees/` "
            "has what git knew about each of them.",
            "",
        ]
    return [
        *lines,
        "To find out how much is left, run `git fsck` in the copy. If another clone "
        "has the missing objects, `git fetch` from it can bring them back.",
    ]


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
    if git.only_unpushed:
        commands += _join_remote(backup, git)
    elif backup.bundle is not None:
        commands += [
            "git clone --quiet --mirror --origin origin git/history.bundle "
            f"{_RESTORED}/.git",
            f"cd {_RESTORED}",
            "git config --remove-section remote.origin",
        ]
    else:
        commands.append(
            f"git init --quiet --bare --object-format={git.object_format} "
            f"{_RESTORED}/.git"
        )
        if git.is_incomplete:
            commands += [
                f"cp -R {GIT_DIRECTORY}/{name} {_RESTORED}/.git/"
                for name in (OBJECTS, PACKED_REFS, SHALLOW)
                if name != SHALLOW or git.is_shallow
            ]
        commands.append(f"cd {_RESTORED}")
    if git.head.branch is not None:
        commands.append(_command("git", "symbolic-ref", "HEAD", git.head.branch))
    else:
        commands.append(f"git update-ref --no-deref HEAD {git.head.commit}")
    for name, target in sorted(git.symbolic_refs.items()):
        commands.append(_command("git", "symbolic-ref", name, target))
    for name, url in sorted(git.remotes.items()):
        commands.append(_command("git", "remote", "add", "--", name, url))
        if name in git.promisors:
            commands.append(
                _command("git", "config", f"remote.{name}.promisor", "true")
            )
    for stash in reversed(git.stashes):
        message = ["-m", stash.message] if stash.message else []
        update = ["update-ref", "--create-reflog", *message, "refs/stash", stash.commit]
        date = shlex.quote(f"@{stash.date}")
        commands.append(f"GIT_COMMITTER_DATE={date} {_command('git', *update)}")
    kept = _kept_refs(backup, git)
    unused = sorted(git.extra_refs.keys() - kept.keys())
    if unused:
        commands += [
            "# These only made git save what they lead to.",
            f"printf 'delete %s\\n' {shlex.join(unused)} | git update-ref --stdin",
        ]
    if not is_bare:
        commands.append("git config core.bare false")
    commands.append("cd ..")
    if f"{GIT_DIRECTORY}/{EXCLUDE}" in backup.git_files:
        commands += [
            f"mkdir -p {_RESTORED}/.git/info",
            f"cp {GIT_DIRECTORY}/{EXCLUDE} {_RESTORED}/.git/{EXCLUDE}",
        ]
    commands += _fill_lfs_store(backup)
    keys = saved_keys(backup.git_files)
    if keys:
        copies = [
            f"cp {GIT_DIRECTORY}/{name} {_RESTORED}/.git/{name}; "
            f"chmod 600 {_RESTORED}/.git/{name}"
            for name in keys
        ]
        commands += [
            "# The keys of git-crypt.",
            f"(umask 077; mkdir -p {_RESTORED}/.git/{GIT_CRYPT_KEYS})",
            *copies,
        ]
    if any(scan.worktree is None for scan in backup.plan.checkouts):
        commands += _fill_checkout(backup, None, git.head, _RESTORED)
        commands += _copy_files("main", _RESTORED)
        commands += _accept_filtered(backup, None, _RESTORED)

    lines = [
        f"## The history and the {what}",
        "",
        _describe_history(backup, git),
        f"This makes the {what} in `{_RESTORED}/`"
        + ("" if is_bare else " and puts the saved files over it")
        + ":",
        "",
        *_commands(commands),
        "",
    ]
    if git.remotes:
        lines += [
            "The URLs of the remotes have no passwords or tokens. git asks for them "
            "when it needs them.",
            "",
        ]
    return [*lines, *_left_to_do(backup)]


def _fill_lfs_store(backup: Backup) -> list[str]:
    """Commands that work whichever objects the Archive gets after this document."""
    lfs = backup.plan.lfs
    if lfs is None or not (lfs.needed or lfs.lacking):
        return []
    objects, checked_out = f"{GIT_DIRECTORY}/{LFS_OBJECTS}", LFS_CHECKED_OUT
    store = f"{_RESTORED}/.git/{LFS_OBJECTS}"
    return [
        "# What Git LFS has. Some of it may be in the files of a checkout.",
        f"mkdir -p {store}",
        f"if [ -d {objects} ]; then cp -R {objects}/. {store}/; fi",
        f"if [ -f {GIT_DIRECTORY}/{checked_out} ]; then",
        "  xargs -0 -n 2 sh -c '",
        f'    place={store}/$(echo $0 | sed "s|^\\(..\\)\\(..\\)|\\1/\\2/&|")',
        '    mkdir -p "${place%/*}" && cp "$1" "$place"',
        f"  ' <{GIT_DIRECTORY}/{checked_out}",
        "fi",
    ]


def _join_remote(backup: Backup, git: GitRecord) -> list[str]:
    """Commands that add the unpushed commits to a clone of the remote."""
    names = tracked_remotes(git.refs, git.remotes)
    first, *others = sorted(names, key=lambda name: name != "origin")
    clone = ["git", "clone", "--quiet", "--mirror", "--origin", "origin"]
    commands = [
        "# This needs the remote. The path of another clone will do as well.",
        _command(*clone, git.remotes[first], f"{_RESTORED}/.git"),
        f"cd {_RESTORED}",
        "git config --remove-section remote.origin",
    ]
    for number, name in enumerate(others, start=1):
        refs = f"+refs/*:refs/private-sync-remote/{number}/*"
        commands.append(_command("git", "fetch", "--quiet", git.remotes[name], refs))
    if backup.bundle is not None:
        commands.append("git bundle unbundle ../git/history.bundle >/dev/null")
    return [
        *commands,
        "# The saved refs take the place of those of the remote.",
        "git for-each-ref --format='delete %(refname)' | "
        "git update-ref --no-deref --stdin",
        "while read -r commit ref; do",
        '  git update-ref "$ref" "$commit" ||',
        '    echo "Not on the remote any more: $commit $ref"',
        f"done <../{GIT_DIRECTORY}/{PACKED_REFS}",
    ]


def _describe_history(backup: Backup, git: GitRecord) -> str:
    if git.only_unpushed:
        commits = ", ".join(git.builds_on[:_MAX_COMMITS])
        if len(git.builds_on) > _MAX_COMMITS:
            commits += f" and {len(git.builds_on) - _MAX_COMMITS:,} more"
        return (
            "`git/history.bundle` has only the commits that were on no remote, as of "
            "the last fetch or push. A restore needs the others from there. "
            f"{_where_it_is(git)}. If a URL has changed, any clone with these commits "
            f"will do: {commits}. If the "
            "remote has removed a branch, `git fetch URL COMMIT` may still get them. "
            f"`{GIT_DIRECTORY}/{PACKED_REFS}` lists all branches, tags and stashes. "
            "With private-sync, clone the remote with `git clone --mirror`, and name "
            "that clone with `--history-from`."
        )
    if git.is_incomplete:
        return (
            f"The repository was a {git.clone_kind} clone, which lacks some of the "
            f"history. `{GIT_DIRECTORY}/{OBJECTS}/` has all that was there, and "
            f"`{GIT_DIRECTORY}/{PACKED_REFS}` lists the branches, tags and stashes."
        )
    if backup.bundle is not None:
        return "`git/history.bundle` has all branches, tags and stashes."
    return "The repository has no commits."


def _fill_checkout(
    backup: Backup, worktree: str | None, head: Head, place: str
) -> list[str]:
    """Commands that restore the index of a Checkout, and its files from the history."""
    files = git_files_directory(checkout_directory(worktree))
    place = shlex.quote(place)
    git = f"git -C {place}"
    commands = []

    def saved(name: str) -> str | None:
        path = f"{files}/{name}"
        return shlex.quote(path) if path in backup.git_files else None

    if head.commit is not None:
        commands.append(f"{git} read-tree HEAD")
    if path := saved(INDEX_CHANGES):
        commands.append(f"{git} update-index -z --index-info <{path}")
    if saved(INTENT_TO_ADD):
        # For now these are empty files in the index, whose content has to exist.
        commands.append(f"{git} hash-object -w /dev/null >/dev/null")
    if commands:
        without_filters = ""
        if _filters(backup, worktree):
            commands.append("# Some files go through a git filter, which isn't run.")
            without_filters = f"{_WITHOUT_FILTERS} "
        commands.append(
            f"{without_filters}{git} checkout-index --all --force --index --quiet"
            # It goes on after a file whose content only the remote has.
            + (" || true" if backup.git and backup.git.is_partial else "")
        )
    if path := saved(INTENT_TO_ADD):
        commands.append(
            f"{git} --literal-pathspecs reset --quiet --intent-to-add "
            "--pathspec-from-file=- --pathspec-file-nul "
            f"$({git} hash-object -t tree /dev/null) <{path}"
        )
    if path := saved(NOT_ON_DISK):
        commands += [
            "# Files that were deleted, or not there for another reason.",
            f"(cd {place} && xargs -0 rm -rf --) <{path}",
        ]
    for name in (SKIP_WORKTREE, ASSUME_UNCHANGED):
        if path := saved(name):
            commands.append(f"{git} update-index -z --{name} --stdin <{path}")
    if any(name.startswith(f"{files}/{STATE}/") for name in backup.git_files):
        commands += [
            "# A merge, rebase or similar that was in progress.",
            f"cp -R {shlex.quote(f'{files}/{STATE}')}/. "
            f'"$({git} rev-parse --absolute-git-dir)/"',
        ]
    return commands


def _filters(backup: Backup, worktree: str | None) -> list[str]:
    """The filters that were in git's config for a Checkout."""
    scans = [scan for scan in backup.plan.checkouts if scan.worktree == worktree]
    return scans[0].filters if scans else []


def _accept_filtered(backup: Backup, worktree: str | None, place: str) -> list[str]:
    """Commands that tell git that the files behind a filter are unchanged."""
    path = f"{git_files_directory(checkout_directory(worktree))}/{FILTERED}"
    if path not in backup.git_files:
        return []
    stand_ins = [
        word
        for name in _filters(backup, worktree)
        if "=" not in name  # `-c` can't have it.
        for word in ("-c", f"filter.{name}.clean={STORED_CONTENT}")
    ]
    refresh = ["--literal-pathspecs", "add", "--refresh"]
    refresh += ["--pathspec-from-file=-", "--pathspec-file-nul"]
    return [
        "# These files didn't differ from what git has of them, which only the filter",
        "# could show. Until you set it up, git may say that they do.",
        f"{_WITHOUT_FILTERS} {_command('git', '-C', place, *stand_ins, *refresh)} "
        f"<{shlex.quote(path)} || true",
    ]


def _left_to_do(backup: Backup) -> list[str]:
    """What the commands don't restore, though the Archive has it."""
    found = [
        (CONFIG, "git's config, such as the upstream of each branch"),
        (HOOKS, "hooks"),
        (ATTRIBUTES, "attributes for this repository alone"),
    ]
    names = backup.git_files
    items = [
        f"- `{GIT_DIRECTORY}/{name}`: {what}"
        for name, what in found
        if any(f"{path}/".startswith(f"{GIT_DIRECTORY}/{name}/") for path in names)
    ]
    items += [
        f"- {display_path(name)}: {what}"
        for name in sorted(names)
        for ending, what in (
            (f"/{WORKTREE_CONFIG}", "config of one checkout"),
            (f"/{SPARSE_CHECKOUT}", "the patterns of a sparse checkout, for `info/`"),
        )
        if name.endswith(ending) and not name.startswith(f"{GIT_DIRECTORY}/{HOOKS}/")
    ]
    refs = backup.git.checkout_refs if backup.git is not None else {}
    if any(
        ref.stands_for not in (None, INDEX) for items in refs.values() for ref in items
    ):
        items.append("- the marks of a `git bisect` in a linked worktree")
    if not items:
        return []
    return [
        "These commands don't restore the following. Some of it can run programs, so "
        f"look at it before you copy what you need to `{_RESTORED}/.git/`:",
        "",
        *items,
        "",
    ]


def _kept_refs(backup: Backup, git: GitRecord) -> dict[str, str]:
    """The refs for worktrees that aren't in the Archive, with what they are."""
    included = {scan.worktree for scan in backup.plan.checkouts}
    kept = {
        head.saved_as: display_path(name)
        for name, head in git.worktree_heads.items()
        if head.saved_as is not None and name not in included
    }
    for worktree, refs in git.checkout_refs.items():
        name = display_path(worktree or "main checkout")
        if worktree not in included:
            for ref in refs:
                what = "staged content" if ref.stands_for == INDEX else "in progress"
                kept[ref.saved_as] = f"{name}, {what}"
    return kept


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
            add += ["--no-checkout", "--detach"]
            commands.append(_command(*add, f"../{place}", head.commit))
        else:
            branch = head.branch.removeprefix("refs/heads/")
            commands.append(_command(*add, "--no-checkout", f"../{place}", branch))
        commands += _fill_checkout(backup, scan.worktree, head, place)
        commands += _copy_files(checkout_directory(scan.worktree), place)
        commands += _accept_filtered(backup, scan.worktree, place)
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
    kept = _kept_refs(backup, git)
    if kept:
        lines += ["## Work in worktrees that aren't here", ""]
        lines += [
            "The history has these refs for commits without a branch, for staged "
            "content as a tree, and for what an operation in progress needs:"
        ]
        lines += ["", *(f"- {ref}: {what}" for ref, what in sorted(kept.items()))]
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
        lines += _git_state_left_out(backup)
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


def _git_state_left_out(backup: Backup) -> list[str]:
    if not backup.includes_history:
        return [
            "- the git history, with all branches and tags",
            "- stashes",
            "- staged content that differs from the file on disk, and which files were "
            "staged or deleted",
            "- a merge, rebase or similar in progress",
            "- git's config, hooks, `info/exclude` and `info/attributes`",
            "- what Git LFS, git-crypt or another tool keeps in the git directory",
        ]
    if backup.git_copy is not None:
        lines = [
            "git couldn't use the repository, so the Archive has a copy of the git "
            "directory. Whatever was damaged or missing is so in the copy too. These "
            "are left out:",
            "",
            "- locks, unfinished files and caches, which git makes again",
            "- hooks whose name ends in `.sample`",
            "- Git LFS objects outside of the git directory, where `lfs.storage` can "
            "put them",
        ]
        if backup.git_copy.without_secrets:
            names = ", ".join(map(display_path, backup.git_copy.without_secrets))
            lines.append(f"- the passwords, tokens and keys in these files: {names}")
        return lines
    lines = [
        "- commits that no branch, tag, stash or HEAD leads to, such as those that "
        "only a reflog has. The reflogs aren't saved either",
        "- settings from files other than the repository's own config, and hooks in a "
        "directory that `core.hooksPath` names, unless they are in a checkout",
        "- Git LFS objects, unless something that is on no remote needs them",
        "- other files in the git directory, such as recorded conflict resolutions "
        "(`rr-cache`) and what another tool keeps there",
    ]
    if backup.git is not None and backup.git.is_incomplete:
        lines.insert(
            0,
            f"- the part of the history that wasn't here, because this is a "
            f"{backup.git.clone_kind} clone. {_where_it_is(backup.git)}",
        )
    if backup.git is not None and backup.git.only_unpushed:
        lines.insert(
            0,
            "- commits that are on a remote, as of the last fetch or push. A restore "
            f"needs the remote for them. {_where_it_is(backup.git)}. If someone has "
            "removed commits there since, by a force push for example, this Archive "
            "doesn't have them either",
        )
    if backup.git is not None and backup.git.without_secrets:
        names = ", ".join(map(display_path, backup.git.without_secrets))
        lines.append(f"- the passwords and tokens in these git settings: {names}")
    return lines


def _where_it_is(git: GitRecord) -> str:
    """The remotes, which have what a clone or an Archive lacks."""
    if not git.remotes:
        return "The repository names no remote that has it"
    remotes = ", ".join(
        f"{display_path(name)} ({display_path(url)})"
        for name, url in sorted(git.remotes.items())
    )
    return f"Its remotes: {remotes}"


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
