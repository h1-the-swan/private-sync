"""Check that an Archive is complete and usable, without keeping anything of it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from private_sync.archive_reader import ArchiveError, NoSpaceError
from private_sync.checked_archive import CheckedArchive, open_archive
from private_sync.damaged_repository import rebuild_damaged
from private_sync.equal_problems import Problem, join_places
from private_sync.exclusive_run import private_directory
from private_sync.git_history import check_objects
from private_sync.git_settings import read_settings
from private_sync.git_status import GitError
from private_sync.lfs_objects import checked_out_objects
from private_sync.manifest_reader import Manifest
from private_sync.parallel import in_parallel
from private_sync.paths import display_path
from private_sync.rebuild import BaseMissing, find_bases, rebuild_repository
from private_sync.saved_state import (
    GIT_COPY,
    STATE,
    WORKTREE_CONFIG,
    Operation,
    checkout_directory,
    git_files_directory,
    operations,
)
from private_sync.state_restorer import TreeMissing, load_index, refused_files


@dataclass
class Verification:
    """An Archive whose files are intact. It is incomplete if the manifest or `problems`
    say so.

    `odd_objects` is what `git fsck` says about objects that are complete, but break a
    rule of git's format. `in_progress` is by the directory of a Checkout in
    the Archive. `base_missing` is why the history wasn't checked, if it needs commits
    from a remote. `need_remotes` are nested repositories whose history was checked, and
    which need a remote for the commits and files that the Archive leaves out.
    """

    manifest: Manifest
    problems: list[Problem] = field(default_factory=list)
    odd_objects: list[str] = field(default_factory=list)
    in_progress: dict[str, list[Operation]] = field(default_factory=dict)
    base_missing: BaseMissing | None = None
    need_remotes: list[Manifest] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return bool(self.manifest.problems or self.problems or self.base_missing)


def verify_archive(
    archive: Path, private_key_file: Path | None, bases: Sequence[Path] = ()
) -> Verification:
    """Unpack an Archive, check every file, and rebuild and check its history
    and staged content. An Archive with only unpushed commits needs one of `bases` for
    the latter, which are those of `restore_archive`.

    Raises ArchiveError or EncryptionError if anything is wrong with it, or if it can't
    be checked here.
    """
    try:
        git_directories = find_bases(bases)
        with private_directory() as temporary:
            root = temporary / "archive"
            root.mkdir(mode=0o700)
            checked = open_archive(archive, private_key_file, root)
            left_out = list(map(Problem, checked.left_out))
            result = Verification(checked.manifest, problems=left_out)

            def verify(item: tuple[int, CheckedArchive]) -> _Verified:
                number, repository = item
                directory = temporary / f"repository-{number}"
                directory.mkdir()
                return _verify_repository(repository, directory, git_directories)

            verified = in_parallel(verify, enumerate(checked.repositories))
            for repository, found in zip(checked.repositories, verified, strict=True):
                _add(result, repository.manifest, found)
            result.base_missing = verified[0].base_missing
            return result
    except NoSpaceError as exc:
        message = f"{exc}. XDG_CACHE_HOME can name a directory on another drive"
        raise ArchiveError(message) from exc
    except GitError as exc:
        raise ArchiveError(f"the git history can't be rebuilt: {exc}") from exc
    except OSError as exc:
        raise ArchiveError(f"can't unpack the Archive: {exc}") from exc


@dataclass
class _Verified:
    """What `Verification` says, for one repository."""

    problems: list[Problem] = field(default_factory=list)
    odd_objects: str | None = None
    in_progress: dict[str | None, list[Operation]] = field(default_factory=dict)
    base_missing: BaseMissing | None = None
    needs_remote: bool = False


def _add(result: Verification, manifest: Manifest, found: _Verified) -> None:
    place = ""
    if manifest.directory or manifest.git_copy is not None:
        place = display_path(manifest.path)
    where = f"{place}: " if place else ""
    if manifest.directory and found.needs_remote:
        result.need_remotes.append(manifest)
    result.problems += [
        replace(it, place=join_places(place, it.place), path=manifest.path)
        for it in found.problems
    ]
    if found.odd_objects is not None:
        lines = found.odd_objects.splitlines()
        result.odd_objects += [where + line for line in lines]
    if manifest.directory and found.base_missing is not None:
        problem = f"the history can't be checked: {found.base_missing}"
        result.problems.append(Problem(problem, place, manifest.path))
    directories = {item.worktree: item.directory for item in manifest.checkouts}
    for worktree, operations_there in found.in_progress.items():
        name = directories[worktree] or f"{where}{checkout_directory(worktree)}"
        result.in_progress[name] = operations_there


def _verify_repository(
    checked: CheckedArchive, temporary: Path, bases: Sequence[Path]
) -> _Verified:
    """Rebuild and check one repository. `temporary` is an empty directory."""
    manifest, result = checked.manifest, _Verified()
    repository = temporary / "repository.git"
    if manifest.includes_history:
        files = checked.whole.files
        checked_out_objects(checked.unpacked.root, files, checked.git_directory)
        try:
            rebuilt = rebuild_repository(checked, repository, bases, temporary=True)
        except BaseMissing as exc:
            if bases:
                message = f"the history can't be checked: {exc}"
                raise ArchiveError(message) from exc
            result.base_missing = exc
            return result
        result.problems = list(map(Problem, rebuilt.problems))
        result.problems += [
            Problem(f"can't be restored, because {of} isn't there", display_path(name))
            for name, of in rebuilt.lacking.items()
        ]
        record = rebuilt.record
        result.needs_remote = record.leaves_out_pushed
        result.odd_objects = check_objects(repository, record)
        for checkout in manifest.checkouts:
            files = checked.root / git_files_directory(checkout.worktree)
            if checkout.head is not None:
                try:
                    index = load_index(
                        repository, checkout.head, files, is_partial=record.is_partial
                    )
                    if index.refused:
                        name = checkout_directory(checkout.worktree)
                        refused = refused_files(index.refused)
                        result.problems.append(Problem(refused, name))
                except TreeMissing as exc:
                    name = checkout_directory(checkout.worktree)
                    result.problems.append(Problem(str(exc), name))
            if (files / WORKTREE_CONFIG).exists():
                read_settings(files / WORKTREE_CONFIG, isolated=True)
            found = operations(files / STATE)
            if found:
                result.in_progress[checkout.worktree] = found
    if manifest.git_copy is not None:
        included = [it.worktree for it in manifest.checkouts]
        damaged = rebuild_damaged(
            checked.root / GIT_COPY,
            temporary / "from-copy",
            repository,
            [name for name in included if name is not None],
        )
        result.problems = list(map(Problem, damaged.problems))
    return result
