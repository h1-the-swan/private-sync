"""Restore the Project in an Archive into an empty directory."""

from __future__ import annotations

import os
import shutil
import stat
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from private_sync.archive_places import is_where_its_files_are
from private_sync.archive_reader import (
    ArchiveError,
    UnpackedArchive,
)
from private_sync.bare_repositories import disarm_repositories
from private_sync.checked_archive import CheckedArchive, open_archive
from private_sync.damaged_repository import (
    DamagedRepository,
    rebuild_damaged,
    restore_index,
    set_leftovers_aside,
)
from private_sync.discovery import is_repo
from private_sync.equal_problems import Problem, join_places
from private_sync.file_modes import at_most
from private_sync.git_crypt import move_keys
from private_sync.git_history import INDEX, GitRecord
from private_sync.git_names import is_git_name, plain_name
from private_sync.git_status import GitError, run_git
from private_sync.lfs_objects import collect_lfs_objects, move_lfs_objects
from private_sync.manifest_reader import Manifest, SavedCheckout
from private_sync.missing_content import (
    Incomplete,
    MissingFiles,
    for_people,
    write_script,
)
from private_sync.paths import display_path, name_some
from private_sync.rebuild import (
    BaseMissing,
    find_bases,
    link_worktree,
    rebuild_repository,
)
from private_sync.restored_links import (
    RestoredLinks,
    leads_through_symlink,
    restore_links,
)
from private_sync.rules import RULES_FILE_NAME
from private_sync.saved_state import (
    GIT_COPY,
    GIT_DIRECTORY,
    LFS_OBJECTS,
    STATE,
    WORKTREE_CONFIG,
    Operation,
    checkout_directory,
    git_files_directory,
    operations,
)
from private_sync.state_restorer import (
    CheckedOut,
    SetAside,
    TreeMissing,
    accept_filtered,
    check_out,
    refused_files,
    restore_state_files,
    restore_worktree_settings,
    write_set_aside,
)

# Exists in the destination for as long as a restore isn't complete.
UNFINISHED = "restore-not-finished"

# What git, or a tool that works with it, may read or run in a git directory.
_GIT_DIRECTORY_NAMES = frozenset(
    "annex branches commondir config config.worktree description git-crypt head hooks "
    "index info lfs logs modules objects packed-refs rebase-apply rebase-merge refs "
    "reftable remotes rr-cache sequencer shallow svn worktrees".split()
)


@dataclass
class RestoredRepository:
    """What was restored of the Project, or of a nested repository. `places` has the new
    path of each Checkout, by its directory in the Archive, and `root` that of the main
    checkout or bare repository.

    `kept_refs` maps refs to the worktrees whose detached commits they hold, because
    those worktrees weren't restored. `kept_work` does so for staged content and what an
    operation in progress needs. `set_aside` is what isn't in effect, and `in_progress`
    is by the directory of a Checkout in the Archive. `base_missing` is why the history
    isn't restored, if it needs commits from a remote. `incomplete` is what a nested
    repository still needs from one. `problems` are what differs from the original in
    ways that a user has to know of.
    """

    manifest: Manifest
    root: Path
    places: dict[str, Path] = field(default_factory=dict)
    kept_refs: dict[str, str] = field(default_factory=dict)
    kept_work: dict[str, str] = field(default_factory=dict)
    set_aside: SetAside = field(default_factory=SetAside)
    in_progress: dict[str, list[Operation]] = field(default_factory=dict)
    base_missing: BaseMissing | None = None
    incomplete: Incomplete | None = None
    problems: list[Problem] = field(default_factory=list)


@dataclass(kw_only=True)
class Restoration(RestoredRepository):
    """A restored Project. Its `problems` include those that may concern any repository.
    `script` completes the nested repositories that need their remotes."""

    destination: Path
    nested: list[RestoredRepository] = field(default_factory=list)
    links: RestoredLinks = field(default_factory=RestoredLinks)
    script: Path | None = None

    @property
    def incomplete_nested(self) -> list[RestoredRepository]:
        return [it for it in self.nested if it.incomplete is not None]

    @property
    def misplaced(self) -> dict[str, Path]:
        """The new places of nested Checkouts that aren't where their files were in the
        Project, by directory in the Archive."""
        return {
            directory: place
            for repository in self.nested
            for directory, place in repository.places.items()
            if place != _new_path(directory, self.places)
        }

    @property
    def all_problems(self) -> list[Problem]:
        """Those of the Project, and then those of each nested repository."""
        return [it for of in (self, *self.nested) for it in of.problems]

    @property
    def has_problems(self) -> bool:
        return bool(
            self.manifest.problems
            or self.all_problems
            or self.base_missing
            or self.incomplete_nested
        )

    @property
    def is_project_restored(self) -> bool:
        """Whether nothing is wrong with the Project, apart from its nested
        repositories. The Archive can still have less than all of it."""
        manifest = self.manifest
        return not (
            manifest.own_notices(manifest.problems)
            or manifest.git_copy is not None
            or self.problems
            or self.base_missing
            or self.incomplete
        )


def restore_archive(
    archive: Path,
    destination: Path,
    private_key_file: Path | None,
    *,
    bases: Sequence[Path] = (),
    before_finishing: Callable[[], None] = lambda: None,
) -> Restoration:
    """Rebuild a Project below `destination`, which must be empty or not exist yet.

    `bases` are repositories, or directories with some, that can have the commits which
    an Archive leaves out because they are on a remote.
    After a failure, `destination` is as it was before. `before_finishing` is called
    when everything is in its place. Raises ArchiveError or EncryptionError.
    """
    git_directories = find_bases(bases)
    with restoring_into(destination, before_finishing) as new:
        checked = open_archive(archive, private_key_file, new.unfinished)
        return _restore(checked, new, git_directories)


@dataclass
class NewDirectory:
    """A destination that is being filled. `unfinished` is an empty private directory in
    it, and `created` lists everything else that is to be removed after a failure."""

    destination: Path
    unfinished: Path
    created: list[Path] = field(default_factory=list)


@contextmanager
def restoring_into(
    destination: Path, before_finishing: Callable[[], None]
) -> Iterator[NewDirectory]:
    """Leave `destination` as it was before if anything fails.

    Only the user can look into it until everything has its mode. Raises ArchiveError
    unless it is empty or can be created, and in place of a GitError or OSError.
    """
    was_created = _prepare(destination)
    destination = destination.resolve()
    new = NewDirectory(destination, destination / UNFINISHED)
    try:
        with _closed_to_others(destination):
            new.unfinished.mkdir(mode=0o700)
            yield new
            before_finishing()
            shutil.rmtree(new.unfinished)
    except BaseException as exc:
        for path in new.created:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                with suppress(OSError):
                    path.unlink(missing_ok=True)
        if not any(map(os.path.lexists, new.created)):
            shutil.rmtree(new.unfinished, ignore_errors=True)
        if was_created:
            with suppress(OSError):
                destination.rmdir()
        if isinstance(exc, GitError):
            message = f"the git repository can't be rebuilt: {exc}"
            raise ArchiveError(message) from exc
        if isinstance(exc, OSError):
            where = display_path(str(destination))
            raise ArchiveError(f"can't restore into {where}: {exc}") from exc
        raise


@contextmanager
def _closed_to_others(directory: Path) -> Iterator[None]:
    """Keep others out of a directory for now, if the file system has modes."""
    mode = stat.S_IMODE(directory.stat().st_mode)
    with suppress(OSError):
        directory.chmod(mode & ~0o077)
    try:
        yield
    finally:
        with suppress(OSError):
            directory.chmod(mode)


def _prepare(destination: Path) -> bool:
    """Make sure of an empty directory, and return whether it had to be created."""
    where = display_path(str(destination))
    try:
        destination.mkdir()
        return True
    except FileNotFoundError as exc:
        raise ArchiveError(
            f"can't create {where}, because the directory above it doesn't exist"
        ) from exc
    except FileExistsError:
        pass
    except OSError as exc:
        raise ArchiveError(f"can't create {where}: {exc.strerror}") from exc
    try:
        with os.scandir(destination) as entries:
            if next(entries, None) is None:
                return False
    except OSError as exc:
        raise ArchiveError(f"can't use {where}: {exc.strerror}") from exc
    raise ArchiveError(f"{where} isn't empty. Name a new or an empty directory")


def _restore(
    archive: CheckedArchive, new: NewDirectory, bases: Sequence[Path]
) -> Restoration:
    manifest = archive.manifest
    places = _Places(new)
    root = places.new_sibling([manifest.name])
    result = Restoration(manifest, root, destination=new.destination)
    places.moves[manifest.path] = root
    for repository in archive.repositories:
        if repository.manifest.includes_history:
            collect_lfs_objects(
                archive.unpacked.root, manifest.files, repository.git_directory
            )
    result.problems += map(Problem, archive.left_out)
    archive.forget_left_out()
    sources = _set_nested_aside(archive)
    restorer = _Restorer(archive, result, places, sources, bases)
    restorer.run()
    restorers = [restorer]
    # In this order, one that is nested in another comes after it.
    of_nested = archive.repositories[1:]
    for repository in sorted(of_nested, key=lambda it: it.manifest.path):
        if not repository.manifest.has_content:
            continue
        nested = RestoredRepository(
            repository.manifest, places.find_root(repository.manifest, manifest)
        )
        result.nested.append(nested)
        restorer = _Restorer(repository, nested, places, sources, bases)
        restorer.run()
        restorers.append(restorer)
    for restorer in restorers:
        restorer.restore_links(result.links)
    repositories = [result, *result.nested]
    about_files = disarm_repositories(
        [place for it in repositories for place in (it.root, *it.places.values())],
        list(places.git_directories),
    )
    every = {
        name: place
        for repository in repositories
        for name, place in repository.places.items()
    }
    about_files += finish_files(
        archive.unpacked, new.destination, lambda name: _new_path(name, every)
    )
    result.problems += map(Problem, about_files)
    for restorer in restorers:
        restorer.set_aside(root)
    if result.incomplete_nested:
        result.script = places.new_sibling([f"{root.name}-get-from-remotes.sh"])
        write_script(
            result.script,
            [it.incomplete for it in result.incomplete_nested if it.incomplete],
        )
    return result


def _set_nested_aside(archive: CheckedArchive) -> dict[str, Path]:
    """Move the unpacked files of nested Checkouts out of those around them. Returns
    their new places by directory in the Archive."""
    root = archive.unpacked.root
    directories = [
        checkout.directory
        for nested in archive.manifest.nested
        for checkout in nested.checkouts
        if checkout.is_included
    ]
    sources = {}
    for number, name in enumerate(sorted(directories, key=lambda it: -it.count("/"))):
        above = [root.joinpath(*name.split("/")[:i]) for i in range(1, name.count("/"))]
        place = root / name
        if all(map(_is_directory, (*above, place.parent, place))):
            sources[name] = root / f"files-of-nested-{number}"
            os.rename(place, sources[name])
            with suppress(OSError):  # It is only for directories that are empty now.
                os.removedirs(place.parent)
    return sources


def _name_of_files(checkout: SavedCheckout) -> str:
    """The name of the directory that the files of a nested Checkout were in. Its path
    can have another name if the Checkout was copied."""
    name = PurePosixPath(checkout.directory).name
    return "repository" if is_git_name(name) else name


def _new_path(name: str, places: Mapping[str, Path]) -> Path | None:
    """Where a path in the Archive is now, if it is in a Checkout."""
    directory = name
    while directory and directory not in places:
        directory = directory.rpartition("/")[0]
    return places[directory] / name[len(directory) + 1 :] if directory else None


class _Places:
    """Where the parts of a Project go in the new directory.

    `moves` maps directories of the Project to where they are now, and
    `git_directories` are those of the restored repositories.
    """

    def __init__(self, new: NewDirectory) -> None:
        self.moves: dict[str, Path] = {}
        self.git_directories: dict[Path, None] = {}
        # Every Checkout and git directory so far, by each directory that it is in. A
        # Project can have hundreds, so nothing should go through all of them.
        self._inside: dict[Path, list[Path]] = {}
        self._git_identities: set[tuple[int, int] | None] = set()
        self._new = new
        self._taken = {_folded(UNFINISHED)}
        self._not_in_effect: Path | None = None

    def add(self, place: Path, *, is_git_directory: bool = False) -> None:
        """Remember a restored Checkout or git directory, which must exist."""
        for directory in place.parents:
            if directory == self._new.destination:
                break
            self._inside.setdefault(directory, []).append(place)
        if is_git_directory:
            self.git_directories[place] = None
            self._git_identities.add(_identity(place))

    def others_in(self, place: Path, own: Path | None) -> _OtherPlaces:
        """What is inside `place`, apart from the git directory `own`."""
        return _OtherPlaces(
            place, [it for it in self._inside.get(place, ()) if it != own]
        )

    def new_sibling(self, names: list[str]) -> Path:
        """A path in the destination with the first name that is free."""
        candidates = [name for name in names if name and not is_git_name(name)]
        number = 2
        while _folded(candidates[0]) in self._taken:
            if len(candidates) == 1:
                candidates.append(f"{names[-1]}-{number}")
                number += 1
            del candidates[0]
        self._taken.add(_folded(candidates[0]))
        path = self._new.destination / candidates[0]
        self._new.created.append(path)
        return path

    def not_in_effect(self, root: Path) -> Path:
        """The directory for what isn't in effect in any of the repositories."""
        if self._not_in_effect is None:
            self._not_in_effect = self.new_sibling([f"{root.name}-not-in-effect"])
        return self._not_in_effect

    def find_root(self, nested: Manifest, project: Manifest) -> Path:
        """Where a nested repository goes: to its place in the Project, or beside the
        Project if it has none there."""
        main = [it for it in nested.checkouts if it.is_included and not it.worktree]
        # Without a main checkout, git may name a place that is another repository's.
        is_known = (nested.is_bare or bool(main)) and all(
            is_where_its_files_are(it, nested, project) for it in main
        )
        # Nothing is written over the files beside a bare one.
        may_have_files = nested.git_directory != nested.path
        place = None
        if is_known:
            place = self.inside(nested.path, may_have_files=may_have_files)
        if place is not None and os.path.lexists(place / ".bare"):
            place = None  # A symlink there could lead git to another directory.
        if place is None:
            name = _name_of_files(main[0]) if main else nested.name
            is_named = not nested.is_bare or name.endswith(".git")
            place = self.new_sibling([name + ("" if is_named else ".git")])
        else:
            place.mkdir(parents=True, exist_ok=True)
        if is_known:
            self.moves[nested.path] = place
        return place

    def inside(self, path: str, *, may_have_files: bool = False) -> Path | None:
        """Where a directory goes that was inside a restored one of the Project."""
        parents = [str(item) for item in PurePosixPath(path).parents]
        parent = next((item for item in parents if item in self.moves), None)
        if parent is None:
            return None
        place = self.moves[parent]
        parts = PurePosixPath(path).relative_to(parent).parts
        for part in parts:
            if (
                place in self.git_directories
                and plain_name(part) in _GIT_DIRECTORY_NAMES
            ):
                return None
            place = place / part
            # Its files must not end up where git looks for programs to run.
            if is_git_name(part):
                return None
            if os.path.lexists(place) and not _is_directory(place):
                return None
            # The file system may know a git directory by other names as well.
            if _identity(place) in self._git_identities:
                return None
        if place.exists() and any(place.iterdir()):
            is_usable = may_have_files and not is_repo(place)
            return place if is_usable and _has_exact_names(place, parts) else None
        return place


def _has_exact_names(place: Path, parts: Sequence[str]) -> bool:
    """Whether the last parts of an existing path are the names that are listed. A file
    system may find a directory under others too, such as ones in another letter case.
    """
    for part in reversed(parts):
        place = place.parent
        if part not in os.listdir(place):
            return False
    return True


class _OtherPlaces:
    """What belongs to other repositories in a directory that gets the files of one.

    They are compared by what the file system says, which may know them by other names.
    """

    def __init__(self, place: Path, others: Iterable[Path]) -> None:
        self._place = place
        inside = [path for path in others if place in path.parents]
        self._others = {_identity(path) for path in inside}
        self._above = {
            _identity(directory)
            for path in inside
            for directory in path.parents
            if place in directory.parents
        }

    def has(self, path: str, *, is_directory: bool = False) -> bool:
        """Whether something new at a relative path would be in one, or replace it."""
        if not self._others:
            return False
        at, found = self._place, None
        for part in path.split("/"):
            at = at / part
            found = _identity(at)
            if found is None:
                return False
            if found in self._others:
                return True
        return not is_directory and found in self._above


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return info.st_dev, info.st_ino


class _Restorer:
    """Restores the Project without its nested repositories, or one of those."""

    def __init__(
        self,
        archive: CheckedArchive,
        result: RestoredRepository,
        places: _Places,
        sources: Mapping[str, Path],
        bases: Sequence[Path],
    ) -> None:
        self._bases = bases
        self._archive = archive
        self._manifest = archive.manifest
        self._result = result
        self._places = places
        self._sources = sources
        self._git_directory: Path | None = None
        self._record: GitRecord | None = None
        # In place of `git` in the manifest, if git couldn't use the repository.
        self._damaged: DamagedRepository | None = None

    def run(self) -> None:
        with at_most(self._manifest.umask):
            self._run()

    def _run(self) -> None:
        manifest, result = self._manifest, self._result
        included = [item for item in manifest.checkouts if item.is_included]
        if manifest.includes_history:
            self._restore_repository()
        elif manifest.git_copy is not None:
            self._restore_damaged(
                [item.worktree for item in included if item.worktree is not None]
            )
        for checkout in included:
            if checkout.worktree is None:
                result.root.mkdir(exist_ok=True)
                self._put_files(checkout, result.root)
                self._accept_filtered(checkout, result.root)
        # In this order, one that is nested in another comes after it.
        worktrees = [item for item in included if item.worktree is not None]
        for checkout in sorted(worktrees, key=lambda item: item.path or ""):
            self._restore_worktree(checkout)
        self._remove_extra_refs()
        self._restore_rules()

    def restore_links(self, links: RestoredLinks) -> None:
        """Do this once every repository is in its place."""
        restore_links(
            self._manifest,
            self._result.places,
            self._places.moves,
            links,
            has_index=self._git_directory is not None,
        )

    def set_aside(self, root: Path) -> None:
        """Write down what isn't in effect. `root` is that of the Project."""
        result, damaged = self._result, self._damaged
        if damaged is not None:
            leftovers = self._archive.root / "leftovers"
            if set_leftovers_aside(damaged, leftovers):
                result.set_aside.leftovers = leftovers
        if result.set_aside:
            write_set_aside(
                result.set_aside,
                damaged.files if damaged else self._archive.root / GIT_DIRECTORY,
                self._git_directory or result.root / ".git",
                result.root,
                self._places.not_in_effect(root) / self._manifest.directory,
            )

    def _add_problem(self, message: str, inside: str = "") -> None:
        """`inside` is what it is about in the repository."""
        root, place = str(self._result.root), inside
        if self._manifest.directory or self._manifest.git_copy is not None:
            place = join_places(display_path(root), inside)
        self._result.problems.append(Problem(message, place, root))

    def _make_git_directory(self) -> Path:
        """The new place of the git directory, which is like the old one."""
        manifest, root = self._manifest, self._result.root
        directory = root / ".git"
        if manifest.is_bare and manifest.git_directory == manifest.path:
            directory = root
            if root.is_dir():  # It is empty.
                root.rmdir()
        else:
            root.mkdir(exist_ok=True)
            if manifest.is_bare and manifest.git_directory == f"{manifest.path}/.bare":
                directory = root / ".bare"
                (root / ".git").write_text("gitdir: ./.bare\n")
        return directory

    def _restore_damaged(self, worktrees: list[str]) -> None:
        """Restore what git can use of a repository that it couldn't use as it was."""
        result = self._result
        copy = self._archive.root / GIT_COPY
        damaged = self._damaged = rebuild_damaged(
            copy,
            self._archive.root / "from-copy",
            self._make_git_directory(),
            worktrees,
        )
        if damaged.directory is not None:
            self._use(damaged.directory)
        for problem in damaged.problems:
            self._add_problem(problem)
        result.set_aside = damaged.set_aside
        if damaged.directory is not None and not self._manifest.is_bare:
            run_git(damaged.directory, "config", "core.bare", "false", isolated=True)
            for checkout in self._manifest.checkouts:
                if checkout.worktree is None:
                    self._restore_damaged_checkout(checkout, damaged.directory)
        elif damaged.directory is None and result.root.is_dir():
            # There is nothing for it to lead to.
            (result.root / ".git").unlink(missing_ok=True)

    def _restore_damaged_checkout(self, checkout: SavedCheckout, place: Path) -> None:
        damaged = self._damaged
        assert damaged is not None and damaged.directory is not None
        name = checkout_directory(checkout.worktree)
        problem = restore_index(damaged, checkout.worktree, place)
        if problem is not None:
            self._add_problem(problem, display_path(name))
        self._restore_state(checkout, damaged.files / name, place, damaged.directory)

    def _use(self, git_directory: Path) -> None:
        self._git_directory = git_directory
        self._places.add(git_directory, is_git_directory=True)

    def _restore_repository(self) -> None:
        manifest, root = self._manifest, self._result.root
        directory = self._make_git_directory()
        try:
            repository = rebuild_repository(self._archive, directory, self._bases)
        except BaseMissing as exc:
            self._result.base_missing = exc
            if manifest.directory:
                self._add_problem(f"the history isn't restored: {exc}")
            # The git directory is gone. There may be files of another repository.
            if directory == root / ".bare":
                (root / ".git").unlink()
            with suppress(OSError):
                root.rmdir()
            return
        move_lfs_objects(
            self._archive.root / GIT_DIRECTORY / LFS_OBJECTS, directory, is_checked=True
        )
        move_keys(self._archive.root / GIT_DIRECTORY, directory)
        self._use(directory)
        self._record = record = repository.record
        if record.leaves_out_pushed:
            self._result.incomplete = Incomplete(directory, record.promisors)
        for problem in repository.problems:
            self._add_problem(problem)
        if repository.lacking:
            names = [f"{name} at {of}" for name, of in repository.lacking.items()]
            self._add_problem(
                "refs that aren't restored, because their commits aren't on the remote "
                f"any more: {name_some(names)}"
            )
        self._result.set_aside = repository.set_aside
        if not manifest.is_bare:
            run_git(directory, "config", "core.bare", "false", isolated=True)
            for checkout in manifest.checkouts:
                if checkout.worktree is None:
                    self._restore_checkout(checkout, root, directory)

    def _restore_checkout(
        self, checkout: SavedCheckout, place: Path, git_directory: Path
    ) -> None:
        """Restore everything of a Checkout that git knows of."""
        assert self._git_directory is not None and checkout.head is not None
        assert self._record is not None
        files = self._archive.root / git_files_directory(checkout.worktree)
        found = CheckedOut([], [], [])
        try:
            found = check_out(
                place,
                checkout.head,
                files,
                self._manifest.files_of(checkout),
                is_partial=self._record.is_partial,
                is_taken=self._places.others_in(place, self._git_directory).has,
            )
        except TreeMissing as exc:
            where = display_path(str(place))
            self._add_problem(f"{where} has only the saved files: {exc}")
        # git can track a file where another repository has a Checkout now. That has put
        # there what was there, so only a file that is absent is worth a word.
        absent = [
            path
            for path in found.kept_out
            if _is_directory(place / path) or not os.path.lexists(place / path)
        ]
        if absent:
            self._add_problem(
                "files that aren't restored, because another repository is in their "
                f"place: {name_some(absent)}"
            )
        if found.refused:
            self._add_problem(refused_files(found.refused))
        if found.lacking:
            missing = MissingFiles(place, git_directory, found.lacking)
            missing.write_list()
            if self._result.incomplete is not None:
                self._result.incomplete.missing.append(missing)
            else:
                self._add_problem(
                    "files that aren't here, because this is a partial clone and only "
                    f"its remote has their content: {name_some(found.lacking)}. This "
                    f"gets them from there: `{for_people(missing.command)}`"
                )
        for ref in checkout.extra_refs:
            if ref.stands_for not in (None, INDEX):
                run_git(
                    place, "update-ref", ref.stands_for, ref.object_id, isolated=True
                )
        self._restore_state(checkout, files, git_directory, self._git_directory)

    def _restore_state(
        self,
        checkout: SavedCheckout,
        files: Path,
        git_directory: Path,
        repository: Path,
    ) -> None:
        """Restore the state files and settings of a Checkout."""
        found = operations(files / STATE)
        if found:
            self._result.in_progress[checkout.directory] = found
        name = checkout_directory(checkout.worktree)
        restore_state_files(git_directory, files)
        if checkout.worktree is not None:
            move_keys(files, git_directory)
        restore_worktree_settings(
            git_directory,
            repository,
            files / WORKTREE_CONFIG,
            f"{name}/{WORKTREE_CONFIG}",
            self._result.set_aside,
        )

    def _accept_filtered(self, checkout: SavedCheckout, place: Path) -> None:
        if self._git_directory is not None:
            files = self._archive.root / git_files_directory(checkout.worktree)
            accept_filtered(place, files, self._manifest.files_of(checkout))

    def _restore_worktree(self, checkout: SavedCheckout) -> None:
        assert checkout.worktree is not None and checkout.path is not None
        whole = self._archive.whole
        is_known = self._manifest is whole or is_where_its_files_are(
            checkout, self._manifest, whole
        )
        place = self._places.inside(checkout.path) if is_known else None
        if place is None:
            path_name = PurePosixPath(checkout.path).name
            name = path_name if is_known else _name_of_files(checkout)
            place = self._places.new_sibling([name, checkout.worktree])
        place.mkdir(parents=True, exist_ok=True)
        if is_known:
            self._places.moves[checkout.path] = place
        if self._git_directory is not None:
            damaged = self._damaged
            head = damaged.heads[checkout.worktree] if damaged else checkout.head
            assert head is not None
            link_worktree(self._git_directory, checkout.worktree, place, head)
            git_directory = self._git_directory / "worktrees" / checkout.worktree
            if damaged:
                self._restore_damaged_checkout(checkout, git_directory)
            else:
                self._restore_checkout(checkout, place, git_directory)
        self._put_files(checkout, place)
        self._accept_filtered(checkout, place)

    def _put_files(self, checkout: SavedCheckout, place: Path) -> None:
        """Move the unpacked files of a Checkout over what is there from git."""
        self._result.places[checkout.directory] = place
        others = self._places.others_in(place, self._git_directory)
        self._places.add(place)
        source = self._sources.get(checkout.directory)
        if source is None:
            source = self._archive.unpacked.root / checkout.directory
        to_merge = [(source, place)] if source.exists() else []
        while to_merge:
            directory, target = to_merge.pop()
            for entry in list(os.scandir(directory)):
                new = target / entry.name
                is_directory = entry.is_dir(follow_symlinks=False)
                name = str(new.relative_to(place))
                if others.has(name, is_directory=is_directory):
                    # `check_places` compares only names.
                    raise ArchiveError(
                        f"{display_path(str(new))} has the same place as another "
                        "repository on this file system, which may not tell upper from "
                        "lower case. Use a directory on another one"
                    )
                if _is_directory(new):
                    if is_directory:
                        to_merge.append((Path(entry.path), new))
                        continue
                    shutil.rmtree(new)
                elif is_directory and os.path.lexists(new):
                    new.unlink()
                # This replaces a symlink, and doesn't write to where it leads.
                os.replace(entry.path, new)

    def _remove_extra_refs(self) -> None:
        """Remove the refs that only the bundle had, but keep those for worktrees that
        aren't restored."""
        git = self._manifest.git
        if self._git_directory is None or git is None:
            return
        restored = {
            item.worktree for item in self._manifest.checkouts if item.is_included
        }
        kept = git.refs_to_keep(restored)
        for ref in kept:
            if ref.what:
                name = display_path(ref.worktree or "main checkout")
                self._result.kept_work[ref.name] = f"{name}, {ref.what}"
            elif ref.worktree is not None:
                self._result.kept_refs[ref.name] = ref.worktree
        unused = git.extra_refs.keys() - {ref.name for ref in kept}
        commands = "".join(f"delete {name}\n" for name in sorted(unused))
        run_git(
            self._git_directory,
            "update-ref",
            "--stdin",
            stdin=os.fsencode(commands),
            isolated=True,
        )

    def _restore_rules(self) -> None:
        """Write the Rules of a bare repository, which aren't in any Checkout."""
        root = self._result.root
        if self._manifest.is_bare and self._manifest.rules and root.is_dir():
            with open(root / RULES_FILE_NAME, "xb") as file:
                file.write(self._manifest.rules.encode(errors="surrogateescape"))


def finish_files(
    unpacked: UnpackedArchive,
    destination: Path,
    new_path: Callable[[str], Path | None],
) -> list[str]:
    """Set the modes and times of directories, once nothing more is added to them.

    `new_path` gives the place below `destination` of a path in the Archive, if it has
    one. Nothing is reached through a symlink. Returns problems with metadata.
    """
    problems = []
    lost = [str(new_path(name) or name) for name in unpacked.lost_modes]
    if lost:
        problems.append(
            "files without their mode, because the file system refused it or "
            f"others could have acted as you: {name_some(lost)}"
        )
    failed = 0
    known: set[Path] = set()
    directories = unpacked.directories
    for name in sorted(directories, key=lambda name: -name.count("/")):
        path = new_path(name)
        if path is None or not _is_directory(path):
            continue
        if leads_through_symlink(destination, path, known):
            failed += 1
            continue
        metadata = directories[name]
        mode = metadata.mode & ~stat.S_ISUID | stat.S_IRWXU
        try:
            os.chmod(path, mode)
            os.utime(path, ns=(metadata.mtime_ns, metadata.mtime_ns))
        except (OSError, OverflowError):
            failed += 1
    if failed:
        problems.append(f"the mode or time of {failed:,} directories couldn't be set")
    return problems


def _is_directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False


def _folded(name: str) -> str:
    """The same for names that some file system can't tell apart."""
    return unicodedata.normalize("NFC", name).casefold()
