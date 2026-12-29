"""Write the documents in an Archive that explain it to people."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from private_sync.backup_record import Backup, SavedNested, SavedRepository
from private_sync.checkout import CheckoutScan, Notice
from private_sync.conversions import CHECKOUT_SETTINGS
from private_sync.damaged_repository import object_format
from private_sync.equal_problems import (
    Problem,
    problem_of_project,
    problems_in_markdown,
)
from private_sync.git_crypt import saved_keys
from private_sync.git_directory_copy import GitDirectoryCopy
from private_sync.git_history import INDEX, GitRecord, Head, KeptRef
from private_sync.layers import HISTORY, Assignment, Layer
from private_sync.missing_content import WHOLE_HISTORY
from private_sync.object_files import OBJECTS, PACKED_REFS, SHALLOW
from private_sync.paths import display_path, printable, script_lines, script_word
from private_sync.quantities import format_size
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
    MODES,
    NOT_ON_DISK,
    SKIP_WORKTREE,
    SPARSE_CHECKOUT,
    STATE,
    WORKTREE_CONFIG,
    checkout_directory,
    git_files_directory,
)
from private_sync.state_restorer import STORED_CONTENT
from private_sync.unpushed_history import tracked_remotes

# Where the commands in RESTORE.md put the repository and its linked worktrees.
_RESTORED = "restored"
_MAX_COMMITS = 20
_RESTORED_WORKTREES = "restored-worktrees"
# For nested repositories without a checkout.
_RESTORED_REPOSITORIES = "restored-repositories"
# In a git directory. git doesn't run anything because of these.
_PLAIN_DATA = (
    "HEAD", "index", "logs", OBJECTS, PACKED_REFS, "refs", SHALLOW
)  # fmt: skip
# Keeps git from running filters that the user has set up for all repositories.
_WITHOUT_FILTERS = "GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1"


@dataclass(frozen=True)
class _Place:
    """Where commands in RESTORE.md put a repository, and where it is in the Archive.

    `root` gets the main checkout or bare repository. The names of the directories for
    linked worktrees start with `worktrees`. `has_files` means that the saved files of
    the main checkout are there already.
    """

    saved: SavedRepository
    root: str = _RESTORED
    worktrees: str = f"{_RESTORED_WORKTREES}/"
    has_files: bool = False

    @property
    def source(self) -> str:
        directory = self.saved.directory
        return f"{directory}/{GIT_DIRECTORY}" if directory else GIT_DIRECTORY

    def files_of(self, worktree: str | None) -> str:
        """The directory with the git files of a Checkout."""
        return f"{self.source}/{checkout_directory(worktree)}"

    def has(self, name: str) -> bool:
        """Whether the Archive has a git file with this path below `source`."""
        return f"{GIT_DIRECTORY}/{name}" in self.saved.git_files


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
        lines += [
            "## The files and the repository that git couldn't use",
            "",
            *_damaged_repository(_Place(backup), backup.git_copy),
        ]
    elif not backup.includes_history or backup.git is None:
        lines += _files_without_history(backup)
    else:
        what = "bare repository" if project.is_bare else "main checkout"
        lines += [
            f"## The history and the {what}",
            "",
            *_repository(_Place(backup), backup.git),
            *_worktrees(_Place(backup), backup.git, "## The linked worktrees"),
        ]
    lines += _nested_repositories(backup)
    return _document(lines)


def _nested_repositories(backup: Backup) -> list[str]:
    """Commands that make repositories of the files that are in place already."""
    lines = []
    for nested in backup.nested:
        plan = nested.plan
        name = display_path(f"{plan.outer.directory}/{plan.path}")
        is_here = any(scan.worktree is None for scan in plan.checkouts)
        root = f"{_RESTORED_REPOSITORIES}/{nested.directory.rpartition('/')[2]}"
        if is_here:
            root = f"{_restored_checkout(plan.outer.worktree)}/{plan.path}"
        prefix = f"{_RESTORED_WORKTREES}/{nested.directory.replace('/', '-')}-"
        place = _Place(nested, root, prefix, has_files=is_here)
        if nested.git_copy is not None:
            lines += [f"### {name}", "", *_damaged_repository(place, nested.git_copy)]
        elif nested.git is not None and nested.includes_history:
            title = "Its linked worktrees:"
            lines += [f"### {name}", "", *_repository(place, nested.git)]
            lines += _worktrees(place, nested.git, title)
            lines += _get_from_remotes(place, nested.git)
        lines += [""] * bool(lines and lines[-1])
    if not lines:
        return []
    return [
        "",
        "## Nested repositories",
        "",
        "The commands above have restored their files, without git. These make "
        "repositories of them. Those without a checkout go to "
        f"`{_RESTORED_REPOSITORIES}/`.",
        "",
        *lines,
    ]


def _restored_checkout(worktree: str | None) -> str:
    return _RESTORED if worktree is None else f"{_RESTORED_WORKTREES}/{worktree}"


def _get_from_remotes(place: _Place, git: GitRecord) -> list[str]:
    """What completes a repository of which the Archive has only unpushed commits."""
    if not git.leaves_out_pushed:
        return []
    root = script_word(place.root)
    names = [script_word(name) for name in git.promisors]
    commands = [f"git -C {root} config remote.{name}.promisor true" for name in names]
    commands += [f"git -C {root} fetch --no-filter --refetch {name}" for name in names]
    commands += [
        f"git -C {root} fetch --no-filter --depth={WHOLE_HISTORY} {name}"
        for name in names
    ]
    for scan in place.saved.plan.checkouts:
        checkout = place.root
        if scan.worktree is not None:
            checkout = place.worktrees + scan.worktree
        commands.append(
            f"git -C {script_word(checkout)} checkout-index --all --index --quiet"
        )
        commands += _remove_deleted(place, scan.worktree, checkout)
    return [
        "",
        "The next commands need the remotes and git 2.36 or later. They get the older "
        "commits, and the files that didn't change since. They keep the files that are "
        "there:",
        "",
        *(f"    {command}" for command in script_lines(commands)),
    ]


def _damaged_repository(place: _Place, copy: GitDirectoryCopy) -> list[str]:
    plan, root = place.saved.plan, script_word(place.root)
    git_directory = plan.project.git_directory
    assert git_directory is not None
    source = f"{place.source}/{GIT_COPY.partition('/')[2]}"
    names = {path.removeprefix(f"{GIT_COPY}/").split("/")[0] for path in copy.files}
    commands = []
    if OBJECTS in names:
        commands = [
            f"git init --quiet --bare --object-format={object_format(git_directory)} "
            f"{root}/.git",
            "# What git reads as mere data, in the state that it was in.",
            *(
                f"cp -R {source}/{name} {root}/.git/"
                for name in _PLAIN_DATA
                if name in names
            ),
            f"git --git-dir={root}/.git config core.bare false",
        ]
    elif not place.has_files:
        commands = [f"mkdir -p {root}"]
    lines = [
        "git couldn't use the repository when this Archive was made, so there is no "
        "bundle of its history. This is what git said:",
        "",
        *(f"    {line}" for line in copy.reason.splitlines()),
        "",
        f"`{source}/` is a copy of the git directory. Look at its config and hooks "
        "before you copy those, because they can make git run programs. "
        "`private-sync restore` leaves out what git can't use and what isn't safe, "
        "which these commands don't:",
        "",
    ]
    for scan in plan.checkouts:
        into = place.root
        if scan.worktree is not None:
            into = place.worktrees + scan.worktree
            commands.append(_command("mkdir", "-p", into))
        if scan.worktree is not None or not place.has_files:
            commands += _copy_files(scan.directory, into)
    lines += [*_commands(commands), ""] if commands else []
    if any(scan.worktree is not None for scan in plan.checkouts):
        lines += [
            f"The linked worktrees are then plain directories. `{source}/worktrees/` "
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
    for saved in (backup, *backup.nested):
        for scan in saved.plan.checkouts:
            head = _head_of(saved.git, scan.worktree) if saved.git else None
            belongs_to = f": {_describe_head(head)}" if head else ""
            lines.append(f"- {display_path(scan.directory)}/{belongs_to}")
    return lines


def _repository(place: _Place, git: GitRecord) -> list[str]:
    saved, root = place.saved, script_word(place.root)
    is_bare = saved.plan.project.is_bare
    what = "bare repository" if is_bare else "main checkout"
    # From the directory that the commands below change to.
    above = "/".join([".."] * (place.root.count("/") + 1))
    assert saved.umask is not None
    commands = [
        "# What new files keep from others is as it was in this repository.",
        f"umask {saved.umask:03o}",
    ]
    if git.only_unpushed:
        commands += _join_remote(place, git)
    elif saved.bundle is not None:
        commands += [
            f"git clone --quiet --mirror --origin origin {place.source}/history.bundle "
            f"{root}/.git",
            f"cd {root}",
            "git config --remove-section remote.origin",
        ]
    else:
        commands.append(
            f"git init --quiet --bare --object-format={git.object_format} {root}/.git"
        )
        if git.is_incomplete:
            commands += [
                f"cp -R {place.source}/{name} {root}/.git/"
                for name in (OBJECTS, PACKED_REFS, SHALLOW)
                if name != SHALLOW or git.is_shallow
            ]
        commands.append(f"cd {root}")
    if git.head.branch is not None:
        commands.append(_command("git", "symbolic-ref", "HEAD", git.head.branch))
    else:
        commands.append(f"git update-ref --no-deref HEAD {git.head.commit}")
    for name, target in sorted(git.symbolic_refs.items()):
        commands.append(_command("git", "symbolic-ref", name, target))
    for name, url in sorted(git.remotes.items()):
        commands.append(_command("git", "remote", "add", "--", name, url))
        # Otherwise the commands below would already ask the remote for each file.
        if name in git.promisors and not git.leaves_out_pushed:
            commands.append(
                _command("git", "config", f"remote.{name}.promisor", "true")
            )
    for stash in reversed(git.stashes):
        message = ["-m", stash.message] if stash.message else []
        update = ["update-ref", "--create-reflog", *message, "refs/stash", stash.commit]
        date = script_word(f"@{stash.date}")
        commands.append(f"GIT_COMMITTER_DATE={date} {_command('git', *update)}")
    kept = {ref.name for ref in git.refs_to_keep(saved.plan.checkouts_by_name)}
    unused = sorted(git.extra_refs.keys() - kept)
    if unused:
        commands += [
            "# These only made git save what they lead to.",
            f"printf 'delete %s\\n' {_command(*unused)} | git update-ref --stdin",
        ]
    if not is_bare:
        commands.append("git config core.bare false")
    commands.append(f"cd {above}")
    if place.has(EXCLUDE):
        commands += [
            f"mkdir -p {root}/.git/info",
            f"cp {place.source}/{EXCLUDE} {root}/.git/{EXCLUDE}",
        ]
    commands += _fill_lfs_store(place)
    keys = saved_keys(saved.git_files)
    if keys:
        commands += _copy_keys(place.source, keys, f"{root}/.git")
    if any(scan.worktree is None for scan in saved.plan.checkouts):
        commands += _fill_checkout(place, None, git.head, place.root)
        if not place.has_files:
            commands += _copy_files("main", place.root)
        commands += _accept_filtered(place, None, place.root)

    lines = [
        _describe_history(place, git),
        f"This makes the {what} in {_in_code(place.root)}"
        + ("" if is_bare or place.has_files else " and puts the saved files over it")
        + ":",
        "",
        *_commands(commands),
        "",
    ]
    if git.remotes and not saved.directory:
        lines += [
            "The URLs of the remotes have no passwords or tokens. git asks for them "
            "when it needs them.",
            "",
        ]
    return [*lines, *_left_to_do(place)]


def _copy_keys(source: str, names: list[str], git_directory: str) -> list[str]:
    """`git_directory` is a word of a shell command."""
    copies = []
    for name in names:
        file, place = script_word(f"{source}/{name}"), f"{git_directory}/{name}"
        copies.append(f"cp {file} {place}; chmod 600 {place}")
    return [
        "# The keys of git-crypt.",
        f"(umask 077; mkdir -p {git_directory}/{GIT_CRYPT_KEYS})",
        *copies,
    ]


def _fill_lfs_store(place: _Place) -> list[str]:
    """Commands that work whichever objects the Archive gets after this document."""
    lfs = place.saved.plan.lfs
    if lfs is None or not (lfs.needed or lfs.lacking):
        return []
    objects = f"{place.source}/{LFS_OBJECTS}"
    checked_out = f"{place.source}/{LFS_CHECKED_OUT}"
    store = f"{script_word(place.root)}/.git/{LFS_OBJECTS}"
    return [
        "# What Git LFS has. Some of it may be in the files of a checkout.",
        f"mkdir -p {store}",
        f"if [ -d {objects} ]; then cp -R {objects}/. {store}/; fi",
        f"if [ -f {checked_out} ]; then",
        "  xargs -0 -n 2 sh -c '",
        '    place="$0/$(echo "$1" | sed "s|^\\(..\\)\\(..\\)|\\1/\\2/&|")"',
        '    mkdir -p "${place%/*}" && cp "$2" "$place"',
        f"  ' {store} <{checked_out}",
        "fi",
    ]


def _join_remote(place: _Place, git: GitRecord) -> list[str]:
    """Commands that add the unpushed commits to a clone of the remote."""
    names = tracked_remotes(git.refs, git.remotes)
    first, *others = sorted(names, key=lambda name: name != "origin")
    clone = ["git", "clone", "--quiet", "--mirror", "--origin", "origin"]
    commands = [
        "# This needs the remote. The path of another clone will do as well.",
        _command(*clone, git.remotes[first], f"{place.root}/.git"),
        f"cd {script_word(place.root)}",
        "git config --remove-section remote.origin",
    ]
    for number, name in enumerate(others, start=1):
        refs = f"+refs/*:refs/private-sync-remote/{number}/*"
        commands.append(_command("git", "fetch", "--quiet", git.remotes[name], refs))
    if place.saved.bundle is not None:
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


def _describe_history(place: _Place, git: GitRecord) -> str:
    if git.leaves_out_pushed:
        return (
            f"`{place.source}/{OBJECTS}/` has the commits that were on no remote, as "
            "of the last fetch or push, with all files that differ in them from the "
            "remote. The older commits and the other files are only on the remote. "
            f"{_where_it_is(git)}."
        )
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
            f"history. `{place.source}/{OBJECTS}/` has all that was there, and "
            f"`{place.source}/{PACKED_REFS}` lists the branches, tags and stashes."
        )
    if place.saved.bundle is not None:
        return f"`{place.source}/history.bundle` has all branches, tags and stashes."
    return "The repository has no commits."


def _fill_checkout(
    place: _Place, worktree: str | None, head: Head, checkout: str
) -> list[str]:
    """Commands that restore the index of a Checkout, and its files from the history."""
    record = place.saved.git
    is_partial = record is not None and record.is_partial
    keeps_files = worktree is None and place.has_files
    files = place.files_of(worktree)
    git = f"git -C {script_word(checkout)}"
    commands = []

    def saved(name: str) -> str | None:
        is_there = place.has(f"{checkout_directory(worktree)}/{name}")
        return script_word(f"{files}/{name}") if is_there else None

    if head.commit is not None:
        commands.append(f"{git} read-tree HEAD")
    if path := saved(INDEX_CHANGES):
        commands.append(f"{git} update-index -z --index-info <{path}")
    if saved(INTENT_TO_ADD):
        # For now these are empty files in the index, whose content has to exist.
        commands.append(f"{git} hash-object -w /dev/null >/dev/null")
    if commands:
        without_filters = ""
        if _filters(place, worktree):
            commands.append("# Some files go through a git filter, which isn't run.")
            without_filters = f"{_WITHOUT_FILTERS} "
        settings = "".join(
            f" -c {name}={value}" for name, value in CHECKOUT_SETTINGS.items()
        )
        commands.append(
            f"{without_filters}{git}{settings} checkout-index --all"
            f"{'' if keeps_files else ' --force'} --index --quiet"
            # It goes on after a file that is there, or whose content only the remote
            # has.
            + (" 2>/dev/null || true" if is_partial or keeps_files else "")
        )
    if path := saved(FILTERED):
        commands += [
            "# Make git forget the size of files that a copy may take the place of.",
            f"xargs -0 {git} --literal-pathspecs ls-files --stage -z -- <{path} |",
            f"  {git} update-index -z --index-info",
        ]
    if path := saved(INTENT_TO_ADD):
        commands.append(
            f"{git} --literal-pathspecs reset --quiet --intent-to-add "
            "--pathspec-from-file=- --pathspec-file-nul "
            f"$({git} hash-object -t tree /dev/null) <{path}"
        )
    commands += _remove_deleted(place, worktree, checkout)
    if path := saved(MODES):
        commands += [
            "# Modes that git doesn't record.",
            f"(cd {script_word(checkout)} && xargs -0 -n 2 chmod --) <{path}",
        ]
    for name in (SKIP_WORKTREE, ASSUME_UNCHANGED):
        if path := saved(name):
            commands.append(f"{git} update-index -z --{name} --stdin <{path}")
    state = f"{git_files_directory(worktree)}/{STATE}/"
    if any(name.startswith(state) for name in place.saved.git_files):
        commands += [
            "# A merge, rebase or similar that was in progress.",
            f"cp -R {script_word(f'{files}/{STATE}')}/. "
            f'"$({git} rev-parse --absolute-git-dir)/"',
        ]
    return commands


def _remove_deleted(place: _Place, worktree: str | None, checkout: str) -> list[str]:
    if not place.has(f"{checkout_directory(worktree)}/{NOT_ON_DISK}"):
        return []
    path = script_word(f"{place.files_of(worktree)}/{NOT_ON_DISK}")
    return [
        "# Files that were deleted, or not there for another reason.",
        f"(cd {script_word(checkout)} && xargs -0 rm -rf --) <{path}",
    ]


def _filters(place: _Place, worktree: str | None) -> list[str]:
    """The filters that were in git's config for a Checkout."""
    checkouts = place.saved.plan.checkouts
    scans = [scan for scan in checkouts if scan.worktree == worktree]
    return scans[0].filters if scans else []


def _accept_filtered(place: _Place, worktree: str | None, checkout: str) -> list[str]:
    """Commands that tell git that the files behind a filter are unchanged."""
    if not place.has(f"{checkout_directory(worktree)}/{FILTERED}"):
        return []
    path = f"{place.files_of(worktree)}/{FILTERED}"
    stand_ins = ["-c", "core.autocrlf=input"]
    stand_ins += [
        word
        for name in _filters(place, worktree)
        if "=" not in name  # `-c` can't have it.
        for word in ("-c", f"filter.{name}.clean={STORED_CONTENT}")
    ]
    refresh = ["--literal-pathspecs", "add", "--refresh"]
    refresh += ["--pathspec-from-file=-", "--pathspec-file-nul"]
    return [
        "# These files didn't differ from what git has of them in another form. Until",
        "# their filter or your settings are set up, git may say that they do.",
        f"{_WITHOUT_FILTERS} {_command('git', '-C', checkout, *stand_ins, *refresh)} "
        f"<{script_word(path)} || true",
    ]


def _left_to_do(place: _Place) -> list[str]:
    """What the commands don't restore, though the Archive has it."""
    found = [
        (CONFIG, "git's config, such as the upstream of each branch"),
        (HOOKS, "hooks"),
        (ATTRIBUTES, "attributes for this repository alone"),
    ]
    names, git = place.saved.git_files, place.saved.git
    top = place.source.removesuffix(GIT_DIRECTORY)
    items = [
        f"- `{place.source}/{name}`: {what}"
        for name, what in found
        if any(f"{path}/".startswith(f"{GIT_DIRECTORY}/{name}/") for path in names)
    ]
    items += [
        f"- {display_path(top + name)}: {what}"
        for name in sorted(names)
        for ending, what in (
            (f"/{WORKTREE_CONFIG}", "config of one checkout"),
            (f"/{SPARSE_CHECKOUT}", "the patterns of a sparse checkout, for `info/`"),
        )
        if name.endswith(ending) and not name.startswith(f"{GIT_DIRECTORY}/{HOOKS}/")
    ]
    refs = git.checkout_refs if git is not None else {}
    if any(
        ref.stands_for not in (None, INDEX) for items in refs.values() for ref in items
    ):
        items.append("- the marks of a `git bisect` in a linked worktree")
    if not items:
        return []
    return [
        "These commands don't restore the following. Some of it can run programs, so "
        "look at it before you copy what you need to "
        f"{_in_code(place.root + '/.git/')}:",
        "",
        *items,
        "",
    ]


def _worktrees(place: _Place, git: GitRecord, title: str) -> list[str]:
    scans = [scan for scan in place.saved.plan.checkouts if scan.worktree is not None]
    commands: list[str] = []
    for scan in scans:
        head = _head_of(git, scan.worktree)
        into = f"{place.worktrees}{scan.worktree}"
        add = ["git", "-C", place.root, "worktree", "add", "--quiet", "--force"]
        relative = f"{'../' * (place.root.count('/') + 1)}{into}"
        if head.commit is None:
            branch = (head.branch or "").removeprefix("refs/heads/")
            commands += [
                "# Needs git 2.42 or later, because this branch has no commits.",
                _command(*add, "--orphan", "-b", branch, relative),
            ]
        elif head.branch is None:
            add += ["--no-checkout", "--detach"]
            commands.append(_command(*add, relative, head.commit))
        else:
            branch = head.branch.removeprefix("refs/heads/")
            commands.append(_command(*add, "--no-checkout", relative, branch))
        commands += _fill_checkout(place, scan.worktree, head, into)
        commands += _copy_files(scan.directory, into)
        commands += _accept_filtered(place, scan.worktree, into)
        keys = saved_keys(place.saved.git_files, git_files_directory(scan.worktree))
        if keys:
            own = f'"$(git -C {script_word(into)} rev-parse --absolute-git-dir)"'
            commands += _copy_keys(place.files_of(scan.worktree), keys, own)
    lines: list[str] = []
    if scans:
        lines += [title, "", "They were in these places:", ""]
        lines += [
            f"- {display_path(scan.worktree or '')}: {display_path(str(scan.root))}, "
            f"{_describe_head(_head_of(git, scan.worktree))}"
            for scan in scans
        ]
        lines += ["", f"This makes them in `{_RESTORED_WORKTREES}/`:", ""]
        lines += [*_commands(commands), ""]
    kept = git.refs_to_keep(place.saved.plan.checkouts_by_name)
    if kept:
        is_nested = bool(place.saved.directory)
        heading = "" if is_nested else "## "
        lines += [f"{heading}Work in worktrees that aren't here", ""]
        lines += [
            "The history has these refs for commits without a branch, for staged "
            "content as a tree, and for what an operation in progress needs:"
        ]
        lines += ["", *(f"- {ref.name}: {_kept_for(ref)}" for ref in kept)]
    return lines


def _kept_for(ref: KeptRef) -> str:
    name = display_path(ref.worktree or "main checkout")
    return f"{name}, {ref.what}" if ref.what else name


def _copy_files(source: str, destination: str) -> list[str]:
    # Unlike `cp`, `tar` replaces a symlink and doesn't write to where it leads.
    source, destination = script_word(source), script_word(destination)
    return [f"tar -cf - -C {source} . | tar -xpf - -C {destination}"]


def _head_of(git: GitRecord, worktree: str | None) -> Head:
    return git.head if worktree is None else git.worktree_heads[worktree]


def _describe_head(head: Head) -> str:
    if head.branch is None:
        return f"no branch, at commit {head.commit}"
    branch = f"branch {display_path(head.branch.removeprefix('refs/heads/'))}"
    return f"{branch}, at commit {head.commit}" if head.commit else branch


def _in_code(path: str) -> str:
    """A path in Markdown, which may have any characters."""
    return f"`{path}`" if path.isprintable() and "`" not in path else display_path(path)


def _command(*words: str) -> str:
    return " ".join(map(script_word, words))


def _commands(commands: list[str]) -> list[str]:
    return ["```sh", *script_lines(commands), "```"]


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
    lines += _nested_left_out(backup)
    left_out = {scan.worktree for scan in backup.plan.checkouts}
    worktrees = [item for item in project.worktrees if item.worktree not in left_out]
    if worktrees:
        lines += ["", "## Linked worktrees left out by `--no-worktrees`", ""]
        lines += [
            f"- {display_path(item.worktree or '')}: {display_path(str(item.path))}"
            for item in worktrees
        ]
    ignored = [
        f"    {_place(scan, path.path)}  "
        f"({'apart from files that the history has, ' if path.has_history else ''}"
        f"{_reason(backup, path.assignment)})"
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
    lines += _outside_links(backup)
    lines += _notices("Problems", backup, backup.plan.problems, backup.problems)
    lines += _notices("Notes", backup, project.notes, backup.notes)
    return _document(lines)


def _outside_links(backup: Backup) -> list[str]:
    if not backup.outside_links:
        return []
    lines = [
        "",
        "## Symlinks that lead outside the Project",
        "",
        "The Archive has these symlinks, but nothing of what they lead to. They are "
        "grouped by the place, which wasn't looked at, so it may also be missing.",
        "",
    ]
    for place in backup.outside_links:
        lines.append(f"    {display_path(place.path)}")
        lines += [
            f"      {_place(link.scan, link.path)} -> {display_path(link.leads_to)}"
            for link in place.links
        ]
    return lines


def _nested_left_out(backup: Backup) -> list[str]:
    """What is missing of the repositories inside the Checkouts."""
    lines = []
    from_remote = [
        f"- {_name_of(nested)}. {_where_it_is(nested.git)}"
        for nested in backup.nested
        if nested.git is not None and nested.git.leaves_out_pushed
    ]
    if backup.nested and not backup.includes_history:
        lines += [
            "The Cut-off leaves out their history and other git state, unpushed "
            "commits included, and the files without changes since the last commit:",
            "",
            *(f"- {_name_of(nested)}" for nested in backup.nested),
            "",
        ]
    if from_remote:
        lines += [
            "Of these, the Archive has what is on no remote, as of the last fetch or "
            "push: commits, stashes, staged content and changed files. It doesn't have "
            "the older commits, or the files that are the same as in the last commit "
            "of the remote. A restore needs a remote for those, or another clone. If "
            "the remote is gone by then, or has lost these commits by a force push, "
            "they can't be restored:",
            "",
            *from_remote,
            "",
        ]
    others = [
        f"- {_name_of(nested)}: {_other_state(nested)}"
        for nested in backup.nested
        if nested.git is not None and nested.git.without_secrets
    ]
    if others:
        lines += ["Settings without their passwords and tokens:", "", *others, ""]
    if backup.nested and backup.includes_history:
        lines += [
            "What the section above says about git state is true for each of them too.",
            "",
        ]
    left_out = [
        f"- {_place(scan, path)}"
        for scan in backup.plan.checkouts
        for path in scan.left_out
    ]
    if left_out:
        lines += [
            "A Rule leaves these out with everything in them, unpushed commits "
            "included:",
            "",
            *left_out,
            "",
        ]
    empty = [
        f"- {_place(scan, path)}"
        for scan in backup.plan.checkouts
        for path in scan.empty_submodules
    ]
    if empty:
        lines += [
            "These submodules weren't checked out, so there was nothing to save of "
            "them:",
            "",
            *empty,
            "",
        ]
    return ["", "## Nested repositories", "", *lines[:-1]] if lines else []


def _name_of(nested: SavedNested) -> str:
    return display_path(f"{nested.plan.outer.directory}/{nested.plan.path}")


def _other_state(nested: SavedNested) -> str:
    names = nested.git.without_secrets if nested.git is not None else []
    return ", ".join(map(display_path, names))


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
            "directory. What git couldn't read or find there is the same in the copy. "
            "These are left out:",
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
    backup: Backup,
    of_project: Iterable[Notice],
    of_checkouts: Iterable[tuple[CheckoutScan, Notice]],
) -> list[str]:
    """All of them, where those that differ only in their place are one item."""
    root, is_copied = backup.plan.project.root, backup.git_copy is not None
    problems = [
        problem_of_project(it.code, it.message, root, is_copied=is_copied)
        for it in of_project
    ]
    problems += [
        Problem(
            notice.message,
            _place(scan, notice.path),
            path=str(scan.root / notice.path),
            code=notice.code,
        )
        for scan, notice in of_checkouts
    ]
    lines = problems_in_markdown(problems)
    return ["", f"## {title}", "", *lines] if lines else []


def _document(lines: list[str]) -> str:
    return printable("\n".join(lines)).rstrip("\n") + "\n"
