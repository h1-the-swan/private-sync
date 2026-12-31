"""Ask git about a Checkout without changing it."""

from __future__ import annotations

import hashlib
import os
import re
import signal
import stat
import subprocess
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from private_sync.discovery import dot_git_target
from private_sync.exclusive_run import private_directory
from private_sync.paths import quote_path
from private_sync.sparse_index import TreeEntry, expand, may_be_sparse

# Set when running inside a git hook or `git rebase -x`, and would override `-C`.
_GIT_REPO_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_NAMESPACE",
    # Temporary repositories rely on the usual format.
    "GIT_DEFAULT_REF_FORMAT",
)

_SETTINGS = (
    # Either kind of file system monitor can write into `.git`.
    "core.fsmonitor=false",
    # Trust neither cached directory listings nor a shortened comparison of file times.
    "core.untrackedCache=false",
    "core.trustctime=true",
    "core.checkStat=default",
    # Commands for a whole Project run in its git directory, which may be bare. Only a
    # path the user named, or that one of its Checkouts refers to, is used that way.
    "safe.bareRepository=all",
)


# The mode of an entry in an index that stands for the commit of a submodule.
GITLINK = "160000"

# For repositories made from an Archive, whose content may come from anyone.
_ISOLATED_SETTINGS = (
    "core.hooksPath=/dev/null",
    # The file system they are on may not record who owns them.
    "safe.directory=*",
    # Refuse names that some file system takes for `.git`.
    "core.protectHFS=true",
    "core.protectNTFS=true",
)
_ISOLATED_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_ATTR_NOSYSTEM": "1",
    # Holds the user's attributes, and the config for a git older than 2.32.
    "HOME": os.devnull,
    "XDG_CONFIG_HOME": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_DEFAULT_REF_FORMAT": "files",
    "GIT_ALLOW_PROTOCOL": "none",
    "LC_ALL": "C",
}


_NO_SETTINGS: Mapping[str, str] = {}
# git can also write tree objects to put directories in the place of entries in memory.
WITHOUT_SHORTENING = {"index.sparse": "false"}


class GitError(Exception):
    """git couldn't be run, or failed. `exit_code` is None if it didn't run.

    `output` is what git printed about the failure.
    """

    def __init__(
        self, message: str, exit_code: int | None = None, output: str = ""
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.output = output


def run_git(
    repo_path: Path,
    *args: str,
    stdin: bytes = b"",
    fatal_warning: str | None = None,
    isolated: bool = False,
    settings: Mapping[str, str] = _NO_SETTINGS,
    allow_files: bool = False,
    in_english: bool = False,
    reads_index: bool = False,
) -> str:
    """Run git in a repository without changing it, and return what it printed.

    `fatal_warning` is part of an English message that counts as a failure even if git
    exits with 0. With `isolated`, git uses no settings, hooks, filters or templates of
    the user, so that content from an Archive can't make it run one of their programs.
    `settings` take the place of those in any config file. git fetches from nowhere, or
    only from files with `allow_files`, as reading a bundle counts as that. `in_english`
    is for messages that the caller looks into.

    Every command that looks at the index of a source needs `reads_index`. git may
    otherwise write tree objects to expand or shorten the index of a sparse checkout.
    """
    # --no-optional-locks keeps `git status` from refreshing the index.
    command = ["git", "--no-optional-locks"]
    for setting in _SETTINGS + (_ISOLATED_SETTINGS if isolated else ()):
        command += ["-c", setting]
    command += ["-C", str(repo_path)]
    if _has_lost_its_checkout(repo_path):
        command.append("--work-tree=.")
    command += args
    env = {key: value for key, value in os.environ.items() if key not in _GIT_REPO_ENV}
    # Without these, git may fetch objects that a partial clone doesn't have. The first
    # is enough for every version of git, and the second has clearer messages.
    env["GIT_ALLOW_PROTOCOL"] = "none"
    env["GIT_NO_LAZY_FETCH"] = "1"
    if isolated:
        env = {
            key: value
            for key, value in env.items()
            if not key.startswith("GIT_") or key == "GIT_EXEC_PATH"
        }
        env |= _ISOLATED_ENV
    if allow_files:
        env["GIT_ALLOW_PROTOCOL"] = "file"
    if fatal_warning is not None or in_english:
        env["LC_ALL"] = "C"
    if reads_index:
        settings = {**settings, **WITHOUT_SHORTENING}
    _add_settings(env, settings)
    with _index_to_read(repo_path) if reads_index else nullcontext() as index:
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        try:
            exit_code, stdout, stderr = _run(command, stdin, env)
        except OSError as exc:
            raise GitError(f"could not run git: {exc}") from exc
    errors = stderr.decode(errors="replace").strip()
    if exit_code != 0 or (fatal_warning and fatal_warning in errors):
        # `git fsck` reports missing objects on its standard output.
        reason = errors or stdout.decode(errors="replace").strip()
        message = f"`git {' '.join(args)}` failed: {reason}"
        output = hide_credentials(reason)
        raise GitError(hide_credentials(message), exit_code, output)
    return os.fsdecode(stdout)


@contextmanager
def _index_to_read(repo_path: Path) -> Iterator[Path | None]:
    """A copy of the index that has an entry for each file, or None if git can read the
    one that is there. Raises GitError."""
    directory = dot_git_target(repo_path / ".git") or repo_path
    found = _whole_index(directory)
    if found is None:
        yield None
        return
    content, modified_ns = found
    try:
        with private_directory(_places(repo_path, directory)) as temporary:
            copy = temporary / "index"
            copy.write_bytes(content)
            # git reads files again that may have changed after the index was written.
            os.utime(copy, ns=(modified_ns, modified_ns))
            yield copy
    except OSError as exc:
        raise GitError(f"the index can't be read: {exc}") from exc


def _places(repo_path: Path, git_directory: Path) -> list[Path]:
    """The Checkout and git directories that a git directory belongs to, as far as they
    are known. Raises OSError."""
    places = [repo_path, git_directory]
    try:
        # What git has in the git directory of a linked worktree.
        dot_git = os.fsdecode((git_directory / "gitdir").read_bytes()).rstrip("\n")
        shared = os.fsdecode((git_directory / "commondir").read_bytes()).rstrip("\n")
        places += [(git_directory / dot_git).parent, git_directory / shared]
    except FileNotFoundError:
        pass
    resolved = [Path(os.path.realpath(place)) for place in places]
    return resolved + [it.parent for it in resolved if it.name == ".git"]


def has_sparse_index(git_directory: Path) -> bool:
    """Whether the index of a Checkout has whole directories as entries. Raises GitError
    if it is damaged."""
    return _whole_index(git_directory) is not None


def _whole_index(git_directory: Path) -> tuple[bytes, int] | None:
    """The index of a Checkout with an entry for each file, and the time of the
    original. None if that has no directories as entries, or if there is none."""
    index = git_directory / "index"
    try:
        info = index.stat()
        content = _expanded(git_directory, info.st_ino, info.st_mtime_ns, info.st_size)
    except OSError:
        return None  # git says what is wrong.
    except ValueError as exc:
        raise GitError(f"the index can't be read: {exc}") from exc
    return None if content is None else (content, info.st_mtime_ns)


# Several commands in a row read the same one.
@lru_cache(maxsize=2)
def _expanded(
    git_directory: Path, inode: int, modified_ns: int, size: int
) -> bytes | None:
    """What `expand` returns. All but the first tell a new index from an old one."""
    index = (git_directory / "index").read_bytes()
    if not may_be_sparse(index):
        return None
    object_format = run_git(git_directory, "rev-parse", "--show-object-format")
    id_size = 20 if object_format == "sha1\n" else 32
    return expand(index, id_size, lambda tree: _files_of_tree(git_directory, tree))


def _files_of_tree(repo_path: Path, tree: str) -> Iterator[TreeEntry]:
    for entry in listed_files(run_git(repo_path, *LIST_TREE, tree)):
        yield int(entry.mode, 8), bytes.fromhex(entry.object_id), os.fsencode(
            entry.path
        )


# Prints all files of a commit or tree, for `listed_files`.
LIST_TREE = ("ls-tree", "-r", "-z", "--full-tree")


@dataclass(frozen=True, slots=True)
class TreeFile:
    """A file in a commit, or the commit of a submodule."""

    mode: str
    object_id: str
    path: str


def listed_files(output: str) -> Iterator[TreeFile]:
    """What git printed for `LIST_TREE`."""
    for record in filter(None, output.split("\0")):
        details, _, path = record.partition("\t")
        mode, _, object_id = details.split(" ")
        yield TreeFile(mode, object_id, path)


def create_bare_repository(directory: Path, object_format: str) -> None:
    """Make a new directory with an empty repository for private-sync's own use, or for
    a restore. Raises GitError."""
    directory.mkdir()
    run_git(
        directory, "init", "--quiet", "--bare", "--template=",
        f"--object-format={object_format}", isolated=True,
    )  # fmt: skip


def _has_lost_its_checkout(git_directory: Path) -> bool:
    """Whether this is a git directory whose Checkout is gone, as that of a submodule
    that was removed. git refuses to do anything in it unless it gets another one."""
    try:
        config = os.fsdecode((git_directory / "config").read_bytes())
    except OSError:
        return False
    match = re.search(r"^\s*worktree\s*=\s*(.*?)\s*$", config, re.M | re.I)
    if match is None or not (git_directory / "HEAD").exists():
        return False
    value = re.sub(r"\\(.)", r"\1", match[1].strip('"'))
    return not (git_directory / value).is_dir()


def _add_settings(env: dict[str, str], settings: Mapping[str, str]) -> None:
    """Add settings to an environment. Unlike `-c`, this takes any name."""
    if not settings:
        return
    before = env.get("GIT_CONFIG_COUNT", "")
    number = int(before) if before.isdecimal() else 0
    for key, value in settings.items():
        env[f"GIT_CONFIG_KEY_{number}"] = key
        env[f"GIT_CONFIG_VALUE_{number}"] = value
        number += 1
    env["GIT_CONFIG_COUNT"] = str(number)


def _run(
    command: list[str], stdin: bytes, env: dict[str, str]
) -> tuple[int, bytes, bytes]:
    """Run git in a process group, so that being interrupted also ends its children.

    One that goes on would write into a directory that is being removed.
    """
    pipe = subprocess.PIPE
    with subprocess.Popen(
        command, stdin=pipe, stdout=pipe, stderr=pipe, env=env, process_group=0
    ) as process:
        try:
            stdout, stderr = process.communicate(stdin)
        except BaseException:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            raise
        return process.returncode, stdout, stderr


def check_checkout(root: Path) -> None:
    """Raise GitError unless git accepts `root` as the top of a Checkout.

    git ignores a damaged `.git` directory and looks for a repository further up, so a
    later command could otherwise describe a parent repository.
    """
    answer = run_git(root, "rev-parse", "--is-inside-work-tree", "--show-prefix")
    if answer != "true\n\n":
        raise GitError("git doesn't accept its `.git` as the repository of this path")


def git_status(repo_path: Path, filters: Collection[str] = ()) -> dict[str, str]:
    """Map each path `git status` reports to its two-letter status code.

    Paths are relative to the repository, with "/" separators. One ending in "/" stands
    for a whole directory that git reports as one entry: a gitignored directory or a
    nested repository. Changes in submodules aren't reported. A rename is reported as a
    deletion and an addition, because git may need missing objects to detect one. A file
    removed only from the index has the status of an untracked or gitignored file.

    `filters` are those of `filters_and_promisors`, which aren't run. A file that needs
    one for a comparison then counts as modified.
    """
    output = run_git(
        repo_path,
        "status",
        "--porcelain=v1",
        "-z",
        "--no-renames",
        "--untracked-files=all",
        "--ignored=matching",
        # A damaged submodule makes `git status` fail for the outer repository.
        "--ignore-submodules=all",
        settings=without_filters(filters),
        reads_index=True,
    )
    return {entry[3:]: entry[:2] for entry in output.split("\0") if entry}


@dataclass(frozen=True, slots=True)
class IndexEntry:
    """A path in git's index. `stage` is 0, or from 1 to 3 for a side of a conflict."""

    path: str
    mode: str
    object_id: str
    stage: int = 0
    skip_worktree: bool = False
    assume_unchanged: bool = False

    @property
    def hides_edits(self) -> bool:
        """Whether `git status` doesn't check the file."""
        return self.skip_worktree or self.assume_unchanged

    @property
    def is_submodule(self) -> bool:
        return self.mode == GITLINK


def index_entries(repo_path: Path, *, isolated: bool = False) -> list[IndexEntry]:
    """The index of a Checkout, which can also be named by its own git directory.

    `isolated` is for repositories made from an Archive, into which git may write.
    """
    entries: list[IndexEntry] = []
    options = ("-v", "--stage", "-z")
    output = run_git(
        repo_path, "ls-files", *options, isolated=isolated, reads_index=not isolated
    )
    for record in filter(None, output.split("\0")):
        details, _, path = record.partition("\t")
        tag, mode, object_id, stage = details.split(" ")
        # Lower case means `assume-unchanged`, and S means `skip-worktree`.
        entries.append(
            IndexEntry(
                path, mode, object_id, int(stage), tag in ("S", "s"), tag.islower()
            )
        )
    return entries


def hidden_edits(
    repo_path: Path, entries: Iterable[IndexEntry], filters: Collection[str] = ()
) -> set[str]:
    """Paths whose edits an index flag hides from `git status`.

    A file that can't be read counts as edited, because nothing shows that it isn't.
    `filters` are as for `git_status`.
    """
    edited: set[str] = set()
    to_hash: list[IndexEntry] = []
    mode_changed: set[str] = set()
    for entry in entries:
        if not entry.hides_edits or entry.is_submodule:
            continue
        path = os.path.join(repo_path, entry.path)
        try:
            mode = os.lstat(path).st_mode
        except OSError:
            continue  # Not on disk, as in a sparse checkout.
        if stat.S_ISLNK(mode) and entry.mode == "120000":
            if _blob_id(os.fsencode(os.readlink(path)), entry) != entry.object_id:
                edited.add(entry.path)
        elif not stat.S_ISREG(mode):
            if stat.S_ISLNK(mode):
                edited.add(entry.path)
        elif entry.mode == "120000" or not os.access(path, os.R_OK):
            edited.add(entry.path)
        else:
            to_hash.append(entry)
            if bool(mode & stat.S_IXUSR) != (entry.mode == "100755"):
                mode_changed.add(entry.path)

    if to_hash:
        # git applies line ending conversion before hashing.
        names = "".join(f"{quote_path(entry.path)}\n" for entry in to_hash)
        output = run_git(
            repo_path,
            "hash-object",
            "--stdin-paths",
            stdin=names.encode(),
            settings=without_filters(filters),
        )
        for entry, object_id in zip(to_hash, output.split(), strict=True):
            if object_id != entry.object_id:
                edited.add(entry.path)
    if mode_changed:
        file_mode = run_git(
            repo_path, "config", "--type=bool", "--default=true", "core.fileMode"
        )
        if file_mode.strip() == "true":
            edited |= mode_changed
    return edited


def _blob_id(content: bytes, like: IndexEntry) -> str:
    """The object id of a blob, in the hash algorithm of another entry's id."""
    algorithm = hashlib.sha1 if len(like.object_id) == 40 else hashlib.sha256
    return algorithm(b"blob %d\0" % len(content) + content).hexdigest()


def filters_and_promisors(repo_path: Path) -> tuple[list[str], list[str]]:
    """The filters in git's config that change what git stores of a file, and the
    remotes that a partial clone can get missing objects from. Both are names.

    git runs filters to compare a file with its index, and one such as that of Git LFS
    can then write into the repository. So every command that may do this needs
    `without_filters`.
    """
    pattern = rf"^filter\..*\.(clean|process)$|{_PROMISOR}"
    values = config_values(repo_path, pattern)
    names = (
        key.split(".", 1)[1].rpartition(".")[0]
        for key in values
        if key.startswith("filter.")
    )
    return sorted(set(names)), _promisors(values)


def filter_names(repo_path: Path) -> list[str]:
    """The first part of what `filters_and_promisors` returns."""
    return filters_and_promisors(repo_path)[0]


def without_filters(names: Iterable[str]) -> dict[str, str]:
    """Settings that keep git from running filters."""
    settings = {}
    for name in names:
        settings |= {f"filter.{name}.{kind}": "" for kind in ("clean", "process")}
        settings[f"filter.{name}.required"] = "false"
    return settings


def filtered_files(
    repo_path: Path, filters: Collection[str], paths: Iterable[str]
) -> set[str]:
    """Those paths that go through one of these filters."""
    if not filters:
        return set()
    chosen = filter_attributes(repo_path, paths)
    return {path for path, name in chosen.items() if name in filters}


def filter_attributes(
    repo_path: Path, paths: Iterable[str], *, isolated: bool = False
) -> dict[str, str]:
    """The filter that the attributes of each path name, if they do."""
    names = "".join(f"{path}\0" for path in paths)
    output = run_git(
        repo_path, "check-attr", "-z", "--stdin", "filter", stdin=os.fsencode(names),
        isolated=isolated, reads_index=not isolated,
    )  # fmt: skip
    fields = output.split("\0")
    return {
        path: value
        for path, value in zip(fields[::3], fields[2::3], strict=False)
        if value not in ("unspecified", "unset", "set")
    }


def all_objects(repo_path: Path, *, isolated: bool = False) -> set[str]:
    """The ids of all objects in a repository.

    In a partial clone, asking for a single object that is missing makes git try to
    fetch it, and fail because it may not.
    """
    output = run_git(
        repo_path, "cat-file", "--batch-all-objects", "--unordered",
        "--batch-check=%(objectname)", isolated=isolated,
    )  # fmt: skip
    return set(output.split())


@dataclass(frozen=True, slots=True)
class GitignoreRule:
    """A line that makes git ignore something.

    `source` is the file it is in, relative to the Checkout or absolute.
    """

    source: str
    line: int
    pattern: str


def gitignore_rules(
    root: Path, paths: Iterable[str], *, include_tracked: bool = False
) -> dict[str, GitignoreRule]:
    """The line that makes git ignore each of the paths, relative to a Checkout.

    Paths that git doesn't ignore are left out. With `include_tracked`, a path that
    matches a line is included even if it is tracked, or is a directory that holds
    tracked files. One call for 100,000 paths takes a fraction of a second. Raises
    GitError.
    """
    options = ["--no-index"] if include_tracked else []
    # With "./", a name that starts with ":" isn't taken for special syntax.
    names = "".join(f"./{path}\0" for path in paths)
    try:
        output = run_git(
            root,
            "check-ignore",
            *options,
            "-v",
            "-z",
            "--stdin",
            stdin=os.fsencode(names),
            reads_index=True,
        )
    except GitError as exc:
        if exc.exit_code == 1:  # Nothing is ignored.
            return {}
        raise
    fields = iter(output.split("\0"))
    found: dict[str, GitignoreRule] = {}
    for source, line, pattern, path in zip(
        fields, fields, fields, fields, strict=False
    ):
        if pattern.startswith("!"):
            continue  # It brings the path back.
        if source.startswith(".git/"):
            # Linked worktrees share this file, and get its absolute path.
            source = os.path.join(root, source)
        found[path.removeprefix("./")] = GitignoreRule(source, int(line), pattern)
    return found


def remote_urls(repo_path: Path) -> dict[str, str]:
    """The URL of each remote, by name, without any credentials."""
    return remotes_and_promisors(repo_path)[0]


def remotes_and_promisors(repo_path: Path) -> tuple[dict[str, str], list[str]]:
    """What `remote_urls` returns, and the names of the remotes that a partial clone can
    get missing objects from."""
    values = config_values(repo_path, rf"^remote\..*\.url$|{_PROMISOR}")
    urls = {
        key.removeprefix("remote.").removesuffix(".url"): without_credentials(found[0])
        for key, found in values.items()
        if key.endswith(".url")
    }
    return urls, _promisors(values)


_PROMISOR = r"^remote\..*\.promisor$"


def _promisors(values: Mapping[str, list[str]]) -> list[str]:
    return sorted(
        key.removeprefix("remote.").removesuffix(".promisor")
        for key, found in values.items()
        if key.startswith("remote.")
        and key.endswith(".promisor")
        and found[-1].lower() not in ("false", "no", "off", "0")
    )


def without_credentials(url: str) -> str:
    """A remote URL without a password or token.

    The user name is kept only for SSH, where it is needed and isn't secret.
    """
    scheme, separator, rest = url.partition("://")
    if not separator:
        return url  # A local path, or `user@host:path`, which can't hold a password.
    rest = re.split(r"[?#]", rest)[0]
    authority, slash, path = rest.partition("/")
    if "@" not in authority and re.search(r":\d*[^\d\]:][^\]]*$", authority):
        # What looks like a port is the start of a password with a "/" in it.
        authority, slash, path = rest.rpartition("@")[2].partition("/")
    user_info, at, host = authority.rpartition("@")
    user = user_info.partition(":")[0]
    if at and user and scheme.endswith("ssh"):
        host = f"{user}@{host}"
    return f"{scheme}://{host}{slash}{path}"


def hide_credentials(text: str) -> str:
    """A message with everything removed that may be a password or token in a URL.

    What is between the start of a URL and the last "@" on its line goes, because a
    password can hold any character.
    """
    text = re.sub(r"(?<=://)[^\n]*@", "[removed]@", text)
    return re.sub(r"(://[^\s'\"?#]*[?#])[^\s'\"]+", r"\1[removed]", text)


def config_values(repo_path: Path, pattern: str) -> dict[str, list[str]]:
    """The values of all git settings whose lower-case name matches a pattern."""
    try:
        output = run_git(repo_path, "config", "-z", "--get-regexp", pattern)
    except GitError as exc:
        if exc.exit_code == 1:  # Nothing matches.
            return {}
        raise
    values: dict[str, list[str]] = {}
    for entry in output.split("\0"):
        key, _, value = entry.partition("\n")
        if key:
            values.setdefault(key, []).append(value)
    return values
