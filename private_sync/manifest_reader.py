"""Read the manifest of an Archive, which may have been made by anyone.

Whatever passes is safe to use as a path below a directory, or as an argument to git.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from private_sync.archive import SavedFile
from private_sync.archive_reader import ArchiveError
from private_sync.git_crypt import is_key_file
from private_sync.git_directory_copy import GitDirectoryCopy
from private_sync.git_history import (
    INDEX,
    ExtraRef,
    GitRecord,
    Head,
    PushedCommits,
    Stash,
)
from private_sync.git_names import is_git_name, is_ref_name
from private_sync.layers import HISTORY, LAYERS
from private_sync.lfs_objects import is_lfs_file
from private_sync.manifest import SCHEMA_VERSION
from private_sync.object_files import (
    OBJECTS,
    PACKED_REFS,
    SHALLOW,
    is_object_file,
)
from private_sync.saved_state import (
    ATTRIBUTES,
    CONFIG,
    EXCLUDE,
    FILES_OF_CHECKOUT,
    GIT_COPY,
    GIT_DIRECTORY,
    HOOKS,
    NESTED,
    REFS_OF_CHECKOUT,
    STATE,
    STATE_DIRECTORIES,
    STATE_FILES,
    checkout_directory,
    git_files_directory,
)

_OBJECT_ID_LENGTHS = {"sha1": 40, "sha256": 64}
_KINDS = ("repository", "bare-repository", "directory")
_STATES = ("included", "left-out", "missing")


@dataclass(frozen=True, slots=True)
class SavedCheckout:
    """A Checkout as it was. `path` is None if git had no record of it.

    `state` is "included", "left-out" for a linked worktree that wasn't asked for or
    that is outside of the Project, or "missing". Only the files of an included one are
    in the Archive. `directory` is empty for others of a nested repository.
    """

    directory: str
    worktree: str | None
    path: str | None
    state: str
    head: Head | None
    extra_refs: list[ExtraRef] = field(default_factory=list)

    @property
    def is_included(self) -> bool:
        return self.state == "included"


@dataclass(frozen=True, slots=True)
class SavedNotice:
    """A problem or note from the run that made the Archive, in its own words."""

    code: str
    checkout: str | None
    path: str | None
    message: str


@dataclass
class Manifest:
    """What an Archive says about itself.

    `git` is None for a plain directory, and if git's state isn't known. `git_copy` is
    the copy of a git directory that git couldn't use, which an Archive has in place of
    everything else of git. `bundle` is the
    path of the git bundle in the Archive, and is None without a history or commits.
    `files` holds what was copied from Checkouts, by path in the Archive, and
    `file_layers` the name of the Layer of each. `git_files` holds the other files of
    git, as `saved_state` describes them.

    `umask` is what the files of a repository keep from others, apart from exceptions.

    `nested` are the repositories in the Checkouts. Each has a manifest like that of an
    Archive, whose `directory` is the place of its files of git. `files` is empty there,
    because the Project has all of them. `files_of` tells which are whose.
    """

    created: str
    machine: str
    name: str
    path: str
    kind: str
    git_directory: str | None
    umask: int
    layers: list[str]
    rules: str
    checkouts: list[SavedCheckout]
    git: GitRecord | None
    bundle: str | None
    saved_bundle: SavedFile | None
    files: dict[str, SavedFile]
    file_layers: dict[str, str]
    git_files: dict[str, SavedFile] = field(default_factory=dict)
    git_copy: GitDirectoryCopy | None = None
    problems: list[SavedNotice] = field(default_factory=list)
    notes: list[SavedNotice] = field(default_factory=list)
    directory: str = ""
    nested: list[Manifest] = field(default_factory=list)
    files_by_checkout: dict[str, dict[str, SavedFile]] = field(default_factory=dict)

    def files_of(self, checkout: SavedCheckout) -> dict[str, SavedFile]:
        """The files of a Checkout by their paths in it, without those in nested
        repositories."""
        return self.files_by_checkout.get(checkout.directory, {})

    def leave_out(self, path: str) -> None:
        """Forget a file of a Checkout, given its path in the Archive."""
        if self.files.pop(path, None) is None:
            return
        del self.file_layers[path]
        directory = path
        while directory not in self.files_by_checkout:
            directory = directory.rpartition("/")[0]
        del self.files_by_checkout[directory][path.removeprefix(f"{directory}/")]

    def own_notices(self, notices: Iterable[SavedNotice]) -> list[SavedNotice]:
        """Those that aren't about a nested repository or something in one."""
        checkouts = {item.directory: item.path for item in self.checkouts}
        # One without a Checkout in the Archive only has its path.
        paths = {nested.path for nested in self.nested}
        directories = {
            checkout.directory
            for nested in self.nested
            for checkout in nested.checkouts
            if checkout.is_included
        }

        def is_nested(notice: SavedNotice) -> bool:
            if not notice.checkout or not notice.path:
                return False
            around = checkouts.get(notice.checkout)
            if around and posixpath.normpath(f"{around}/{notice.path}") in paths:
                return True
            place = f"{notice.checkout}/{notice.path}"
            while place and place not in directories:
                place = place.rpartition("/")[0]
            return bool(place)

        return [notice for notice in notices if not is_nested(notice)]

    @property
    def is_repository(self) -> bool:
        return self.kind != "directory"

    @property
    def is_bare(self) -> bool:
        return self.kind == "bare-repository"

    @property
    def has_content(self) -> bool:
        """False if there is nothing to restore of a nested repository, because the
        Cut-off leaves out its history and it has no Checkout in the Project."""
        is_saved = self.includes_history or self.git_copy is not None
        return is_saved or any(item.is_included for item in self.checkouts)

    @property
    def includes_history(self) -> bool:
        return self.git is not None and HISTORY.name in self.layers

    @property
    def layers_left_out(self) -> list[str]:
        return [layer.name for layer in LAYERS if layer.name not in self.layers]


class _Invalid(Exception):
    pass


def parse_manifest(content: bytes) -> Manifest:
    """Raises ArchiveError unless the manifest is complete and consistent."""
    try:
        data = json.loads(content)
        _check_version(data)
        manifest = _manifest(data)
        _check_consistency(manifest)
    except (_Invalid, KeyError, TypeError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, _Invalid) else "a value is missing"
        raise ArchiveError(f"the manifest of the Archive is damaged: {reason}") from exc
    except (ValueError, RecursionError) as exc:
        raise ArchiveError("the manifest of the Archive isn't valid JSON") from exc
    return manifest


def _check_version(data: dict) -> None:
    version = _text(data["schema_version"])
    known = SCHEMA_VERSION.partition(".")[0]
    if version.partition(".")[0] != known:
        raise ArchiveError(
            "the Archive was made by a version of private-sync that this one doesn't "
            "know. Use a newer version"
        )


def _manifest(data: dict) -> Manifest:
    names = [layer.name for layer in LAYERS]
    outer = Manifest(
        created=_text(data["created"]),
        machine=_text(data["machine"]),
        layers=[_one_of(name, names) for name in _list(data["layers"])],
        rules=_text(data["rules"]),
        files=_files(data["files"]),
        file_layers={
            _text(item["path"]): _one_of(item["layer"], names)
            for item in _list(data["files"])
        },
        problems=[_notice(item) for item in _list(data["problems"])],
        notes=[_notice(item) for item in _list(data["notes"])],
        **_repository(data, _checkout),
    )
    for item in _list(data["nested_repositories"]):
        nested = Manifest(
            created=outer.created,
            machine=outer.machine,
            layers=outer.layers,
            rules="",
            files={},
            file_layers={},
            directory=_text(item["directory"]),
            **_repository(item, _nested_checkout),
        )
        outer.nested.append(nested)
    return outer


def _repository(
    data: dict, read_checkout: Callable[[dict, int], SavedCheckout]
) -> dict:
    """What a manifest says in the same way about the Project and a nested one."""
    project, git = data["project"], data["git"]
    length = 0
    if git is not None:
        length = _OBJECT_ID_LENGTHS[_one_of(git["object_format"], _OBJECT_ID_LENGTHS)]
    checkouts = [read_checkout(item, length) for item in _list(data["checkouts"])]
    bundle = git["bundle"] if git is not None else None
    # It is always a file, so its entry doesn't say what a symlink leads to.
    saved_bundle = bundle and _saved_file({**bundle, "link_target": None})
    return {
        "name": _name(project["name"]),
        "path": _absolute_path(project["path"]),
        "kind": _one_of(project["kind"], _KINDS),
        "git_directory": _optional(_absolute_path, project["git_directory"]),
        "umask": _umask(project["umask"]),
        "checkouts": checkouts,
        "git": None if git is None else _git(git, checkouts, length),
        "bundle": None if bundle is None else _text(bundle["path"]),
        "saved_bundle": saved_bundle,
        "git_files": {} if git is None else _files(git["files"]),
        "git_copy": _optional(_git_copy, data["git_directory_copy"]),
    }


def _git_copy(data: dict) -> GitDirectoryCopy:
    copy = GitDirectoryCopy(
        _text(data["reason"]),
        _files(data["files"]),
        list(map(_text, _list(data["without_secrets"]))),
    )
    if not all(path.startswith(f"{GIT_COPY}/") for path in copy.files):
        raise _Invalid("a file of the git directory has the wrong name")
    return copy


def _files(data: object) -> dict[str, SavedFile]:
    files: dict[str, SavedFile] = {}
    for item in _list(data):
        path = _text(item["path"])
        if path in files:
            raise _Invalid("it lists a file twice")
        files[path] = _saved_file(item)
    return files


def _git(data: dict, checkouts: list[SavedCheckout], length: int) -> GitRecord:
    head = _optional(_head, data["head"], length)
    if head is None:
        raise _Invalid("it has no HEAD")
    return GitRecord(
        object_format=data["object_format"],
        refs={
            _ref(item["name"]): _object_id(item["object"], length)
            for item in _list(data["refs"])
        },
        symbolic_refs={
            _ref(item["name"]): _ref(item["target"])
            for item in _list(data["symbolic_refs"])
        },
        head=head,
        worktree_heads={
            item.worktree: item.head
            for item in checkouts
            if item.worktree is not None and item.head is not None
        },
        remotes={
            _text(item["name"]): _text(item["url"]) for item in _list(data["remotes"])
        },
        stashes=[_stash(item, length) for item in _list(data["stashes"])],
        checkout_refs={item.worktree: item.extra_refs for item in checkouts},
        without_secrets=list(map(_text, _list(data["settings_without_secrets"]))),
        is_shallow=_flag(data["is_shallow"]),
        is_partial=_flag(data["is_partial"]),
        pushed=_pushed(data),
        promisors=list(map(_text, _list(data["promisors"]))),
    )


def _pushed(data: dict) -> PushedCommits:
    only_unpushed = _flag(data["only_unpushed"])
    leaves_out_pushed = _flag(data["leaves_out_pushed"])
    if only_unpushed and leaves_out_pushed:
        raise _Invalid("a repository leaves out commits in two ways")
    if only_unpushed:
        return PushedCommits.NOT_IN_BUNDLE
    return PushedCommits.NOT_IN_CLONE if leaves_out_pushed else PushedCommits.INCLUDED


def _stash(data: dict, length: int) -> Stash:
    texts = [_text(data[key]) for key in ("message", "name", "email", "date")]
    message, name, email, date = texts
    # These become a line of a reflog.
    if (
        any(re.search(r"[\n\0]", text) for text in texts)
        or re.search(r"[<>]", name + email)
        or not re.fullmatch(r"\d{1,12} [+-]\d{4}", date, re.ASCII)
    ):
        raise _Invalid("a stash has an invalid description")
    commit = _object_id(data["commit"], length)
    return Stash(commit, _ref(data["saved_as"]), message, name, email, date)


def _extra_ref(data: dict, length: int) -> ExtraRef:
    stands_for = _optional(_text, data["stands_for"])
    if stands_for not in (None, INDEX) and not _ref(stands_for).startswith(
        tuple(f"{name}/" for name in REFS_OF_CHECKOUT)
    ):
        raise _Invalid("a Checkout has a ref that it can't have for itself")
    object_id = _object_id(data["object"], length)
    return ExtraRef(_ref(data["saved_as"]), object_id, stands_for)


def _head(data: dict, length: int) -> Head:
    head = Head(
        _optional(_ref, data["branch"]),
        _optional(_object_id, data["commit"], length),
        _optional(_ref, data["saved_as"]),
    )
    if head.branch is None and (head.commit is None or head.saved_as is None):
        raise _Invalid("a HEAD has neither a branch nor a commit")
    return head


def _checkout(data: dict, length: int) -> SavedCheckout:
    directory = _text(data["directory"])
    if directory != checkout_directory(data["worktree"]):
        raise _Invalid("a Checkout has the wrong directory")
    return _any_checkout(data, directory, length)


def _nested_checkout(data: dict, length: int) -> SavedCheckout:
    directory = _optional(_text, data["directory"])
    if (directory is None) is (data["state"] == "included"):
        raise _Invalid("a Checkout has the wrong directory")
    return _any_checkout(data, directory or "", length)


def _any_checkout(data: dict, directory: str, length: int) -> SavedCheckout:
    worktree = _optional(_name, data["worktree"])
    return SavedCheckout(
        directory,
        worktree,
        _optional(_absolute_path, data["path"]),
        _one_of(data["state"], _STATES),
        _optional(_head, data["head"], length),
        [_extra_ref(item, length) for item in _list(data["extra_refs"])],
    )


def _check_consistency(manifest: Manifest) -> None:
    _check_repository(manifest)
    _check_left_out_commits(manifest)
    directories = {it.directory for it in manifest.checkouts if it.is_included}
    if any(_checkout_of(path) not in directories for path in manifest.files):
        raise _Invalid("a file belongs to no Checkout")
    numbers = {nested.directory for nested in manifest.nested}
    if len(numbers) != len(manifest.nested) or not all(
        re.fullmatch(rf"{NESTED}/[1-9][0-9]*", number) for number in numbers
    ):
        raise _Invalid("a nested repository has the wrong directory")
    for nested in manifest.nested:
        if not nested.is_repository:
            raise _Invalid("a nested repository isn't one")
        _check_repository(nested)
        for checkout in filter(lambda it: it.is_included, nested.checkouts):
            directory = checkout.directory
            outer = _checkout_of(directory)
            inside = directory.removeprefix(f"{outer}/")
            if outer not in directories or directory in (outer, *directories):
                raise _Invalid("a nested repository is in no Checkout, or in two")
            if not all(map(_is_name, inside.split("/"))):
                raise _Invalid("a name can't be used")
            directories.add(directory)
    by_checkout = manifest.files_by_checkout
    for path, saved in manifest.files.items():
        directory = path
        while directory not in directories:
            directory = directory.rpartition("/")[0]
        of_checkout = by_checkout.setdefault(directory, {})
        of_checkout[path.removeprefix(f"{directory}/")] = saved
    for nested in manifest.nested:
        nested.files_by_checkout = by_checkout


def _check_left_out_commits(manifest: Manifest) -> None:
    """The Project and nested repositories have different ways to leave out commits that
    are on a remote. A restore of one that has the other's would be incomplete without a
    word about it."""
    if (manifest.git is not None and manifest.git.leaves_out_pushed) or any(
        nested.git is not None and nested.git.only_unpushed
        for nested in manifest.nested
    ):
        raise _Invalid("a repository leaves out commits in a way that it can't")


def _check_repository(manifest: Manifest) -> None:
    names = [item.worktree for item in manifest.checkouts]
    if len(set(names)) != len(names):
        raise _Invalid("it lists a Checkout twice")
    included = [item for item in manifest.checkouts if item.is_included]
    if manifest.is_bare and any(item.worktree is None for item in included):
        raise _Invalid("a bare repository has a main checkout")
    if not manifest.is_repository and names != [None]:
        raise _Invalid("a plain directory has linked worktrees")
    for item in included:
        if item.path is None or (manifest.includes_history and item.head is None):
            raise _Invalid("it doesn't say where a Checkout was")
    if manifest.is_repository and HISTORY.name in manifest.layers:
        if (manifest.git is None) is (manifest.git_copy is None):
            raise _Invalid("it has no git state, or two")
        if manifest.git is not None:
            git = manifest.git
            may_have_bundle = bool(git.refs or git.extra_refs) and not git.is_incomplete
            has_bundle = manifest.bundle is not None
            # Without unpushed commits, there is nothing to put into a bundle.
            is_optional = git.only_unpushed and not has_bundle
            if may_have_bundle is not has_bundle and not is_optional:
                raise _Invalid("its refs and its history don't agree")
    elif manifest.bundle is not None or manifest.git_copy is not None:
        raise _Invalid("it has a history that the Cut-off leaves out")
    if manifest.git is not None:
        _check_extra_refs(manifest.git)
        if manifest.git.leaves_out_pushed and not manifest.git.is_incomplete:
            raise _Invalid("its refs and its history don't agree")
        if manifest.git_files and HISTORY.name not in manifest.layers:
            raise _Invalid("it has files of git that the Cut-off leaves out")
        for path, saved in manifest.git_files.items():
            is_object = manifest.git.is_incomplete and _is_file_of_clone(path, saved)
            if manifest.git.only_unpushed and path == f"{GIT_DIRECTORY}/{PACKED_REFS}":
                is_object = saved.target is None
            if not is_object and not _is_git_file(path, saved, manifest.checkouts):
                raise _Invalid("a file of git has the wrong name")


def _check_extra_refs(git: GitRecord) -> None:
    """These get deleted, so they mustn't be refs that the Project had."""
    heads = [git.head, *git.worktree_heads.values()]
    names = [head.saved_as for head in heads if head.saved_as is not None]
    names += [stash.saved_as for stash in git.stashes]
    names += [ref.saved_as for refs in git.checkout_refs.values() for ref in refs]
    others = git.refs.keys() | git.symbolic_refs.keys()
    if len(set(names)) != len(names) or not others.isdisjoint(names):
        raise _Invalid("two refs have the same name")


def _is_file_of_clone(path: str, saved: SavedFile) -> bool:
    """Whether a file is one of those that a shallow or partial clone has in place of a
    bundle."""
    if saved.target is not None:
        return False
    name = path.removeprefix(f"{GIT_DIRECTORY}/")
    directory, _, rest = name.partition("/")
    return name in (SHALLOW, PACKED_REFS) or (
        directory == OBJECTS and is_object_file(rest)
    )


def _is_git_file(path: str, saved: SavedFile, checkouts: list[SavedCheckout]) -> bool:
    """Whether a file has one of the names that `saved_state` describes."""
    hooks = f"{GIT_DIRECTORY}/{HOOKS}"
    if path == hooks or path.startswith(f"{hooks}/"):
        return True
    if saved.target is not None:
        return False
    if path in (f"{GIT_DIRECTORY}/{name}" for name in (CONFIG, EXCLUDE, ATTRIBUTES)):
        return True
    name = path.removeprefix(f"{GIT_DIRECTORY}/")
    if is_lfs_file(name, saved) or is_key_file(name, saved):
        return True
    for checkout in checkouts:
        directory = f"{git_files_directory(checkout.worktree)}/"
        if path.startswith(directory):
            name = path.removeprefix(directory)
            if name in FILES_OF_CHECKOUT:
                return True
            if checkout.worktree is not None and is_key_file(name, saved):
                return True
            parts = name.split("/")
            return parts[0] == STATE and (
                (len(parts) == 2 and parts[1] in STATE_FILES)
                or (len(parts) == 3 and parts[1] in STATE_DIRECTORIES)
            )
    return False


def _checkout_of(path: str) -> str:
    """The directory of the outer Checkout that a path in an Archive is in."""
    parts = path.split("/", 2)
    return "/".join(parts[: 1 if parts[0] == "main" else 2])


def _saved_file(data: dict) -> SavedFile:
    target = _optional(_text, data["link_target"])
    checksum = _optional(_text, data["sha256"])
    if type(data["size"]) is not int or (target is None) is (checksum is None):
        raise _Invalid("a file has no size or checksum")
    return SavedFile(data["size"], checksum, target)


def _notice(data: dict) -> SavedNotice:
    return SavedNotice(
        _text(data["code"]),
        _optional(_text, data["checkout"]),
        _optional(_text, data["path"]),
        _text(data["message"]),
    )


def _optional(read, value, *args):
    return None if value is None else read(value, *args)


def _list(value: object) -> list:
    if not isinstance(value, list):
        raise _Invalid("a list is missing")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise _Invalid("a text is missing")
    try:
        value.encode(errors="surrogateescape")
    except UnicodeEncodeError as exc:
        raise _Invalid("a text has invalid characters") from exc
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise _Invalid("a value isn't true or false")
    return value


def _one_of(value: object, allowed) -> str:
    if value not in allowed:
        raise _Invalid("a value isn't one of those allowed")
    return _text(value)


def _name(value: object) -> str:
    """A name for one file or directory."""
    name = _text(value)
    if not _is_name(name) or is_git_name(name):
        raise _Invalid("a name can't be used")
    return name


def _is_name(name: str) -> bool:
    """Whether a name is that of one file or directory, and not that of git data."""
    return name not in ("", ".", "..", ".git") and not re.search(r"[/\0]", name)


def _absolute_path(value: object) -> str:
    path = _text(value)
    if not re.match(r"/(?!/)", path) or "\0" in path or os.path.normpath(path) != path:
        raise _Invalid("a path isn't absolute")
    return path


def _umask(value: object) -> int:
    text = _optional(_text, value) or "000"
    if not re.fullmatch("0[0-7][0-7]", text):
        raise _Invalid("a umask isn't valid")
    return int(text, 8)


def _ref(value: object) -> str:
    name = _text(value)
    if not is_ref_name(name):
        raise _Invalid("a ref has a name that git doesn't allow")
    return name


def _object_id(value: object, length: int) -> str:
    text = _text(value)
    if not re.fullmatch(rf"[0-9a-f]{{{length}}}", text):
        raise _Invalid("an object id isn't valid")
    return text
