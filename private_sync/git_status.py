"""Ask git about a Checkout without changing it."""

from __future__ import annotations

import hashlib
import os
import re
import signal
import stat
import subprocess
from collections.abc import Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from private_sync.paths import quote_path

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


# The exit code of git for an option it doesn't know.
_USAGE = 129
_DIRECTORY = "040000"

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
) -> str:
    """Run git in a repository without changing it, and return what it printed.

    `fatal_warning` is part of an English message that counts as a failure even if git
    exits with 0. With `isolated`, git uses no settings, hooks, filters or templates of
    the user, so that content from an Archive can't make it run one of their programs.
    `settings` take the place of those in any config file. git fetches from nowhere, or
    only from files with `allow_files`, as reading a bundle counts as that. `in_english`
    is for messages that the caller looks into.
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
    _add_settings(env, settings)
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
        return self.mode == "160000"


def index_entries(repo_path: Path, *, isolated: bool = False) -> list[IndexEntry]:
    """The index of a Checkout, which can also be named by its own git directory."""
    entries: list[IndexEntry] = []
    options = ("-v", "--stage", "-z")
    try:
        # Without this, git writes tree objects into the repository to expand an index
        # that has whole directories as entries.
        output = run_git(repo_path, "ls-files", "--sparse", *options, isolated=isolated)
    except GitError as exc:
        if exc.exit_code != _USAGE:  # git before 2.35 doesn't have it.
            raise
        output = run_git(repo_path, "ls-files", *options, isolated=isolated)
    for record in filter(None, output.split("\0")):
        details, _, path = record.partition("\t")
        tag, mode, object_id, stage = details.split(" ")
        if mode == _DIRECTORY:
            entries += _entries_of_tree(repo_path, path, object_id, isolated)
            continue
        # Lower case means `assume-unchanged`, and S means `skip-worktree`.
        entries.append(
            IndexEntry(
                path, mode, object_id, int(stage), tag in ("S", "s"), tag.islower()
            )
        )
    return entries


def _entries_of_tree(
    repo_path: Path, directory: str, tree: str, isolated: bool
) -> list[IndexEntry]:
    """The entries for a directory outside of a sparse checkout. It ends in "/"."""
    output = run_git(
        repo_path, "ls-tree", "-r", "-z", "--full-tree", tree, isolated=isolated
    )
    entries = []
    for record in filter(None, output.split("\0")):
        details, _, path = record.partition("\t")
        mode, _, object_id = details.split(" ")
        entries.append(
            IndexEntry(directory + path, mode, object_id, skip_worktree=True)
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
    values = _config_values(repo_path, pattern)
    names = (
        key.split(".", 1)[1].rpartition(".")[0]
        for key in values
        if key.startswith("filter.")
    )
    return sorted(set(names)), _promisors(values)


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
        isolated=isolated,
    )  # fmt: skip
    fields = output.split("\0")
    return {
        path: value
        for path, value in zip(fields[::3], fields[2::3], strict=False)
        if value not in ("unspecified", "unset", "set")
    }


_LFS_POINTER = re.compile(
    rb"version https?://[^\n]+\n(?:ext-[^\n]+\n)*"
    rb"oid sha256:([0-9a-f]{64})\nsize (\d+)\n"
)
_LFS_POINTER_LIMIT = 1024


def lfs_files_without_changes(
    repo_path: Path, entries: Collection[IndexEntry]
) -> set[str]:
    """The paths whose file is the one that git has a Git LFS pointer to.

    A pointer names the checksum of the file, so this doesn't need Git LFS.
    """
    if not entries:
        return set()
    ids = sorted({entry.object_id for entry in entries})
    sizes = run_git(
        repo_path,
        "cat-file",
        "--batch-check=%(objectname) %(objectsize)",
        stdin="".join(f"{name}\n" for name in ids).encode(),
    )
    small = [
        name
        for name, size in (line.split(" ") for line in sizes.splitlines())
        if size.isdecimal() and int(size) < _LFS_POINTER_LIMIT
    ]
    pointers = {
        name: match
        for name in small
        if (match := _LFS_POINTER.fullmatch(_blob(repo_path, name)))
    }
    return {
        entry.path
        for entry in entries
        if entry.object_id in pointers
        and _has_checksum(repo_path, entry, *pointers[entry.object_id].groups())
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


def _blob(repo_path: Path, object_id: str) -> bytes:
    return os.fsencode(run_git(repo_path, "cat-file", "blob", object_id))


def _has_checksum(
    repo_path: Path, entry: IndexEntry, checksum: bytes, size: bytes
) -> bool:
    try:
        with open(repo_path / entry.path, "rb") as file:
            info = os.fstat(file.fileno())
            is_executable = bool(info.st_mode & stat.S_IXUSR)
            if info.st_size != int(size) or is_executable != (entry.mode == "100755"):
                return False
            return hashlib.file_digest(file, "sha256").hexdigest() == checksum.decode()
    except OSError:
        return False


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
    values = _config_values(repo_path, rf"^remote\..*\.url$|{_PROMISOR}")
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


def _config_values(repo_path: Path, pattern: str) -> dict[str, list[str]]:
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
