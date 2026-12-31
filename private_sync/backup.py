"""Save one Project as an Archive on a Target."""

from __future__ import annotations

import itertools
import os
import re
import shutil
import stat
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from private_sync.archive import VANISHED, ArchiveName, ArchiveWriter, writing_archive
from private_sync.archive_documents import not_included_document, restore_document
from private_sync.backup_record import (
    MANIFEST,
    NOT_INCLUDED,
    RESTORE,
    BackedUpFile,
    Backup,
    SavedNested,
    SavedRepository,
    files_size,
)
from private_sync.checkout import UNREADABLE, CheckoutScan, Notice
from private_sync.config import Target, load_target
from private_sync.contents import estimate_files_size
from private_sync.databases import databases_left_out
from private_sync.encryption import check_encryption
from private_sync.exclusive_run import AlreadyRunning, exclusive_run
from private_sync.file_modes import usual_mode
from private_sync.free_space import free_space
from private_sync.git_crypt import (
    has_keys,
    not_saved_notice,
    save_keys,
    worktree_notice,
)
from private_sync.git_directory_copy import GitDirectoryCopy, save_git_directory
from private_sync.git_history import (
    GitRecord,
    PushedCommits,
    check_bundle,
    create_borrowing_repository,
    create_bundle,
    packed_refs,
    read_git_record,
    save_object_files,
)
from private_sync.git_status import GitError
from private_sync.history import HistoryForm, directory_size
from private_sync.layers import HISTORY, LAYERS, Layer, layers_through
from private_sync.lfs_objects import on_remote_notice, save_lfs_objects
from private_sync.manifest import manifest_document
from private_sync.object_files import (
    OBJECTS,
    PACKED_REFS,
    SHALLOW,
    borrow_objects,
    object_directories,
)
from private_sync.old_archives import delete_old_archives
from private_sync.outside_links import find_outside_links
from private_sync.parallel import in_parallel
from private_sync.paths import display_path
from private_sync.plan import Plan, plan_project
from private_sync.project import Project, resolve_project
from private_sync.quantities import format_size
from private_sync.repo_folder import (
    RepoFolders,
    check_home,
    check_machine,
    repo_folder,
)
from private_sync.saved_state import (
    BUNDLE,
    GIT_DIRECTORY,
    NESTED,
    checkout_directory,
    git_directories,
    git_files_directory,
)
from private_sync.state_saver import save_git_state
from private_sync.unpushed_history import (
    BundleHeader,
    needed_commits,
    read_bundle_header,
)
from private_sync.unpushed_objects import save_unpushed_objects
from private_sync.user_directories import cache_place

# What git says if the cache is full, or one of its processes was killed for using too
# much memory (9) or for making too large a file (25).
_CANNOT_WRITE = re.compile(
    "No space left on device|File too large|Disk quota exceeded|Read-only file system"
    r"|died of signal (?:9|25)\b"
)

MISSING_CHECKOUT = "missing-checkout"

# About how many bytes a file takes in an Archive for its tar header and its entry in
# the manifest. It was 40 to 150 in measurements, depending mostly on the names.
_SIZE_BESIDE_CONTENT = 80

# How often a history is saved anew because a repository has changed meanwhile.
_ATTEMPTS = 3


class BackupError(Exception):
    """Nothing was saved."""


def prepare_target(name: str, machine: str) -> Target:
    """Read a Target from the config, and check all that doesn't depend on a Project.

    Raises BackupError, ConfigError or EncryptionError.
    """
    target = load_target(name)
    _check_directory(target)
    if target.public_key is not None:
        check_encryption(target.public_key)
    if target.path.resolve().is_relative_to(cache_place().resolve()):
        raise BackupError(
            f"the Target {target.name} is inside {cache_place()}, the directory for "
            "temporary files, which private-sync cleans up. Set XDG_CACHE_HOME to "
            "another place"
        )
    try:
        check_machine(machine)
        check_home()
    except ValueError as exc:
        raise BackupError(str(exc)) from exc
    return target


def create_backup(
    project: Path | Project,
    target: Target,
    *,
    machine: str,
    cut_off: Layer = LAYERS[-1],
    include_worktrees: bool = True,
    max_size: int | None = None,
    warn_of_low_space: Callable[[LowSpace], None] = lambda _: None,
    before_finishing: Callable[[], None] = lambda: None,
    should_stop: Callable[[], bool] = lambda: False,
    folders: RepoFolders | None = None,
) -> Backup:
    """Write a new Archive of a Project with every Layer up to the Cut-off.

    `target` is from `prepare_target`. Projects of the same run share `folders`.

    The Target is written to only once everything else is ready, and the content is
    known to have at most `max_size` bytes. `warn_of_low_space` is called just before
    that if the Archive may not fit, and the run goes on. `before_finishing` is called
    just before the Archive gets its name. After that, only a failing Target can stop
    it. Then old Archives are deleted if the Target has a number to keep and this
    Archive has content and no problems, for as long as `should_stop` returns False.

    Raises BackupError, EncryptionError, ProjectError or RulesError if nothing was
    saved. Anything less is a problem in the result.
    """
    _check_directory(target)
    if not isinstance(project, Project):
        project = resolve_project(project)
    root = project.root
    try:
        folder = repo_folder(target.path, root, machine)
    except ValueError as exc:
        raise BackupError(str(exc)) from exc
    sources = [root, *project.separate_directories]
    for source in sources:
        if folder.resolve().is_relative_to(source):
            raise BackupError(
                f"the Target {target.name} is inside the Project, in "
                f"{display_path(str(source))}, where nothing may be written"
            )
    try:
        if folders is not None:
            folders.claim(folder, project)
    except ValueError as exc:
        raise BackupError(str(exc)) from exc
    except OSError as exc:
        raise BackupError(f"can't write to the Target: {exc}") from exc

    is_encrypted = target.public_key is not None
    name = ArchiveName(root.name, cut_off.name, include_worktrees, is_encrypted)
    try:
        with exclusive_run(root, outside_of=[*sources, target.path]) as run:
            plan = plan_project(project, include_worktrees=include_worktrees)
            _check_size(plan, cut_off, max_size)
            plan, saved = _save_usable_history(
                plan, cut_off, run.directory, include_worktrees=include_worktrees
            )
            _check_size(plan, cut_off, max_size, saved)
            databases = databases_left_out(plan, cut_off)
            outside_links = find_outside_links(plan, cut_off)
            low_space = _find_low_space(plan, cut_off, saved, folder, target)
            _check_directory(target)  # All this can take long enough to unmount it.
            if low_space is not None:
                warn_of_low_space(low_space)
            with writing_archive(
                folder,
                name,
                target.public_key,
                run=run,
                before_finishing=before_finishing,
            ) as writer:
                backup = Backup(
                    plan=plan,
                    cut_off=cut_off,
                    machine=machine,
                    include_worktrees=include_worktrees,
                    path=writer.path,
                    created=writer.created,
                    databases=databases,
                    outside_links=outside_links,
                    git=saved[0].record,
                    nested=[
                        SavedNested(
                            plan=nested,
                            cut_off=cut_off,
                            directory=f"{NESTED}/{number}",
                            git=of_nested.record,
                        )
                        for number, (nested, of_nested) in enumerate(
                            zip(plan.nested, saved[1:], strict=True), start=1
                        )
                    ],
                )
                files = [of_one.files for of_one in saved]
                _write_content(
                    backup, writer, files, run.directory, is_encrypted=is_encrypted
                )
            backup.size = writer.size
            is_usable = not (backup.has_problems or plan.is_empty)
            if target.keep is not None and is_usable:
                backup.old_archives = delete_old_archives(
                    target.path,
                    backup.path,
                    backup.size,
                    name,
                    backup.created,
                    target.keep,
                    should_stop=should_stop,
                )
    except AlreadyRunning as exc:
        raise BackupError(str(exc)) from exc
    except OSError as exc:
        raise BackupError(f"can't write the Archive: {exc}") from exc
    backup.free_space = free_space(backup.path.parent, target.path)
    return backup


def _check_directory(target: Target) -> None:
    if not target.path.is_dir():
        raise BackupError(
            f"the directory of the Target {target.name} doesn't exist: {target.path}. "
            "If it is on a drive, check that the drive is mounted"
        )


def _check_size(
    plan: Plan,
    cut_off: Layer,
    max_size: int | None,
    saved: Sequence[_SavedHistory] = (),
) -> None:
    """Stop if the content is too large, with that of the history once it is saved.

    The estimated size of the history isn't used, because loose objects can take many
    times the space that they need in a bundle.
    """
    if max_size is None:
        return
    size = files_size(plan, cut_off)
    includes = ""
    repositories = [it for it in (plan, *plan.nested) if it.project.is_repository]
    if HISTORY in layers_through(cut_off) and repositories:
        history = _known_history_size(plan, cut_off, saved)
        if saved:
            history += plan.lfs_size(cut_off)
        size += history
        includes = f", of which the history takes {format_size(history)}"
        if not saved and any(it.git_error is None for it in repositories):
            includes = ", not counting all of the history"
    if size > max_size:
        raise BackupError(
            f"the content up to {cut_off.name} has {format_size(size)} ({size:,} "
            f"bytes) before compression{includes}. That is more than --max-size, which "
            f"is {format_size(max_size)} ({max_size:,} bytes). `private-sync preview` "
            "shows what is large, and the size at every Cut-off"
        )


def _known_history_size(
    plan: Plan, cut_off: Layer, saved: Sequence[_SavedHistory]
) -> int:
    """The bytes that are saved of git, without what Git LFS keeps."""
    if HISTORY not in layers_through(cut_off):
        return 0
    # That of a repository that git can't use is known from the start.
    size = sum(
        it.history_size or 0 for it in (plan, *plan.nested) if it.git_error is not None
    )
    return size + sum(directory_size(it.files) for it in saved if it.files)


@dataclass(frozen=True)
class LowSpace:
    """An Archive of the Project at `root` that may not fit on the Target. Both sizes
    are in bytes, and `estimate` is that of the Archive."""

    root: Path
    estimate: int
    free: int


def _find_low_space(
    plan: Plan,
    cut_off: Layer,
    saved: Sequence[_SavedHistory],
    folder: Path,
    target: Target,
) -> LowSpace | None:
    """Compare the free space with an estimate, if the content might not fit.

    An estimate reads parts of every file, so there is none if the content would fit
    even without compression. One that fails means no warning.
    """
    free = free_space(folder, target.path)
    if free is None:
        return None
    history = _known_history_size(plan, cut_off, saved)
    layers = layers_through(cut_off)
    files = sum(it.files for it in plan.layer_totals() if it.layer in layers)
    # What git stores is compressed already.
    fixed = history + files * _SIZE_BESIDE_CONTENT
    if files_size(plan, cut_off) + plan.lfs_size(cut_off) + fixed <= free:
        return None
    try:
        estimate = fixed + estimate_files_size(plan.checkouts, layers)
        for lfs in plan.all_lfs:
            lfs.sample()
            estimate += lfs.compressed_size(lfs.to_save(cut_off))
    except Exception:
        return None
    return LowSpace(plan.project.root, estimate, free) if estimate > free else None


@dataclass
class _SavedHistory:
    """What git knows about a repository, and a directory with the files that hold it.
    Both are None for a plain directory, and for a repository that git can't use."""

    record: GitRecord | None = None
    files: Path | None = None


def _save_usable_history(
    plan: Plan, cut_off: Layer, temporary: Path, *, include_worktrees: bool
) -> tuple[Plan, list[_SavedHistory]]:
    """Save the history of the Project and of each nested repository, in this order.

    If git fails, the repository may have changed since it was planned, so this tries
    once more with a new plan, which is part of the result. After that, git can't use
    the repository.
    """
    errors: dict[Path, GitError] = {}
    failed: set[Path] = set()
    for attempt in itertools.count(1):
        directory = temporary / str(attempt)
        found = _save_histories(plan, cut_off, directory)
        failures = {
            repository.project.git_directory: saved
            for repository, saved in zip((plan, *plan.nested), found, strict=True)
            if isinstance(saved, GitError)
        }
        if not failures:
            break
        shutil.rmtree(directory)
        for git_directory, error in failures.items():
            if not _is_about_repository(error):
                raise BackupError(f"can't save the git history: {error}") from error
            assert git_directory is not None
            if git_directory in failed or attempt >= _ATTEMPTS:
                errors[git_directory] = error
            failed.add(git_directory)
        plan = plan_project(
            plan.project,
            rules=plan.rules,
            include_worktrees=include_worktrees,
            git_errors=errors,
        )
    return plan, [saved for saved in found if isinstance(saved, _SavedHistory)]


def _save_histories(
    plan: Plan, cut_off: Layer, temporary: Path
) -> list[_SavedHistory | GitError]:
    def save(item: tuple[int, Plan]) -> _SavedHistory | GitError:
        number, repository = item
        directory = temporary / str(number)
        directory.mkdir(parents=True)
        try:
            return _save_history(repository, cut_off, directory)
        except GitError as exc:
            return exc

    return in_parallel(save, enumerate((plan, *plan.nested)))


def _is_about_repository(error: GitError) -> bool:
    """False if git couldn't be run, was killed, or couldn't write to the cache."""
    was_ended = error.exit_code is None or error.exit_code < 0
    return not was_ended and not _CANNOT_WRITE.search(str(error))


def _save_history(plan: Plan, cut_off: Layer, temporary: Path) -> _SavedHistory:
    """Raises GitError."""
    if not plan.project.is_repository or plan.git_error is not None:
        return _SavedHistory()
    includes_history = HISTORY in layers_through(cut_off)
    try:
        record = read_git_record(plan.project)
        if not includes_history:
            return _SavedHistory(record)
        repository, git_files = temporary / "history.git", temporary / GIT_DIRECTORY
        written = temporary / "written.git"
        create_borrowing_repository(plan.project, record, repository, written)
        git_files.mkdir()
        save_git_state(plan, record, repository, written, git_files)
        if plan.history_form is HistoryForm.UNPUSHED_OBJECTS:
            smaller = _save_only_unpushed(plan, record, repository, written, git_files)
            if smaller is not None:
                return _SavedHistory(smaller, git_files)
        if plan.history_form is HistoryForm.UNPUSHED_COMMITS:
            record.pushed = PushedCommits.NOT_IN_BUNDLE
        if record.is_incomplete:
            project = plan.project
            save_object_files(project, record, repository, written, git_files)
        else:
            _save_bundle(record, repository, temporary)
        return _SavedHistory(record, git_files)
    except GitError:
        if not includes_history:
            # The record would only add details to the documents.
            return _SavedHistory()
        raise


def _save_only_unpushed(
    plan: Plan, record: GitRecord, repository: Path, written: Path, git_files: Path
) -> GitRecord | None:
    """Save the unpushed commits of a nested repository. Returns None if the Archive
    needs all of its history."""
    try:
        saved = save_unpushed_objects(plan.project, record, repository, git_files)
    except GitError:
        # It may lack a part of the history that a copy of its files does without.
        saved = None
    if saved is None:  # Leave no trace of the attempt.
        shutil.rmtree(git_files / OBJECTS, ignore_errors=True)
        for name in (SHALLOW, PACKED_REFS):
            (git_files / name).unlink(missing_ok=True)
        (repository / SHALLOW).unlink(missing_ok=True)
        assert plan.project.git_directory is not None
        sources = object_directories(plan.project.git_directory)
        borrow_objects(repository, [*sources, written / OBJECTS])
    return saved


def _save_bundle(record: GitRecord, repository: Path, temporary: Path) -> None:
    bundle = temporary / BUNDLE
    header = BundleHeader()
    if create_bundle(repository, record, bundle):
        check_bundle(bundle, record, temporary / "check.git", repository)
        header = read_bundle_header(bundle)
    if record.only_unpushed:
        needed = needed_commits(record.refs, record.required_refs, header)
        record.builds_on = sorted(needed.required)
        # A bundle leaves out the refs that lead to nothing else.
        refs = temporary / GIT_DIRECTORY / PACKED_REFS
        refs.write_bytes(packed_refs(record))


def _write_content(
    backup: Backup,
    writer: ArchiveWriter,
    git_files: Sequence[Path | None],
    temporary: Path,
    *,
    is_encrypted: bool,
) -> None:
    """`git_files` has the directory with those of the Project, and of each nested
    repository."""
    plan = backup.plan
    apart = [nested.project.separate_directories for nested in plan.nested]
    others = [*plan.project.separate_directories, *itertools.chain(*apart)]
    others += [nested.project.git_directory for nested in plan.nested]
    repositories = (backup, *backup.nested)
    for number, (saved, files) in enumerate(zip(repositories, git_files, strict=True)):
        copy = temporary / f"copy-{number}"
        _write_git(saved, writer, files, others, copy, with_keys=is_encrypted)
    writer.add_document(RESTORE, restore_document(backup))
    for scan in backup.plan.checkouts:
        directory = checkout_directory(scan.worktree)
        writer.add_directory(scan.root, directory)
        for file in backup.files_to_copy(scan):
            result = writer.copy(scan.root, file.path, directory)
            backup.files.append(BackedUpFile(directory, file, result))
            if result.notice is not None:
                is_note = result.notice.code == VANISHED
                notices = backup.notes if is_note else backup.problems
                notices.append((scan, result.notice))
        if backup.includes_history:
            _write_unusual_directories(backup, scan, writer)
        if not scan.root.is_dir():
            message = (
                "files are missing in the Archive, because the directory went away "
                "while it was being saved"
            )
            backup.problems.append((scan, Notice(MISSING_CHECKOUT, "", message)))
        _add_notices(backup, scan)
    copies = {
        file.result.saved.sha256: f"{file.directory}/{file.scanned.path}"
        for file in backup.files
        if file.result.saved is not None and file.result.saved.sha256 is not None
    }
    for number, (saved, files) in enumerate(zip(repositories, git_files, strict=True)):
        if files is not None:
            _save_lfs_objects(saved, copies, writer, temporary / f"lfs-{number}")
    backup.problems += plan.nested_notices(lambda nested: nested.problems)
    backup.notes += plan.nested_notices(lambda nested: nested.project.notes)
    writer.add_document(NOT_INCLUDED, not_included_document(backup))
    writer.add_document(MANIFEST, manifest_document(backup))


def _write_unusual_directories(
    backup: Backup, scan: CheckoutScan, writer: ArchiveWriter
) -> None:
    """Record the modes of directories that a checkout from the history would make with
    others."""
    if backup.umask is None:
        return
    usual = usual_mode(backup.umask, is_executable=True)
    known = {""}
    for file in scan.files:
        path = file.path.rpartition("/")[0]
        while path not in known:
            known.add(path)
            place = scan.root / path
            if _has_other_mode(place, usual):
                # From the top, so that none is made without its own mode.
                for directory in (*reversed(PurePosixPath(path).parents[:-1]), path):
                    name = f"{scan.directory}/{directory}"
                    writer.add_directory(scan.root / directory, name)
            path = path.rpartition("/")[0]


def _has_other_mode(directory: Path, usual: int) -> bool:
    try:
        return stat.S_IMODE(directory.lstat().st_mode) != usual
    except OSError:
        return False  # It is gone, and `copy` says so about the files in it.


def _write_git(
    saved: SavedRepository,
    writer: ArchiveWriter,
    git_files: Path | None,
    others: Collection[Path],
    temporary: Path,
    *,
    with_keys: bool,
) -> None:
    """Write what the Archive has of one repository beside the files in Checkouts and
    what Git LFS keeps.

    `others` are directories that are saved as something else. `with_keys` is whether to
    save the keys of git-crypt.
    """
    plan = saved.plan
    if saved.includes_history:
        _write_keys(saved, writer, with_keys=with_keys)
    if plan.git_error is not None and saved.includes_history:
        git_directory = plan.project.git_directory
        assert git_directory is not None
        copy = GitDirectoryCopy(f"git failed: {plan.git_error}")
        saved.git_copy = copy
        temporary.mkdir()
        plan.problems += save_git_directory(
            git_directory,
            [path for path in others if path != git_directory],
            copy,
            writer,
            temporary,
            saved.directory,
            with_keys=with_keys,
        )
    if git_files is not None:
        into = saved.place_of(GIT_DIRECTORY)
        for name in _files_and_symlinks_below(git_files):
            result = writer.copy(git_files, name, into)
            if result.notice is not None or result.saved is None:
                raise BackupError(f"the copy of {name} {result.notice.message}")
            saved.git_files[f"{GIT_DIRECTORY}/{name}"] = result.saved


def _files_and_symlinks_below(directory: Path) -> list[str]:
    """The relative paths of all files and symlinks in a directory, sorted."""
    found = []
    for dirpath, dirnames, filenames in os.walk(directory):
        links = [name for name in dirnames if os.path.islink(f"{dirpath}/{name}")]
        found += [f"{dirpath}/{name}" for name in (*links, *filenames)]
    return sorted(os.path.relpath(path, directory) for path in found)


def _write_keys(
    saved: SavedRepository, writer: ArchiveWriter, *, with_keys: bool
) -> None:
    """Save the keys of git-crypt, or say why not. The copy of a repository that git
    can't use has them already."""
    plan = saved.plan
    git_directory = plan.project.git_directory
    if git_directory is None:
        return
    places = git_directories(git_directory)
    here = plan.checkouts_by_name
    if not with_keys:
        if any(map(has_keys, places.values())):
            plan.project.notes.append(not_saved_notice())
        return
    if plan.git_error is not None:
        return
    for worktree, place in places.items():
        if worktree is not None and worktree not in here:
            if has_keys(place):
                plan.project.notes.append(worktree_notice(worktree))
            continue
        name = GIT_DIRECTORY if worktree is None else git_files_directory(worktree)
        keys = save_keys(place, writer, saved.place_of(name))
        saved.git_files |= {f"{name}/{path}": it for path, it in keys.files.items()}
        plan.problems += keys.problems


def _save_lfs_objects(
    saved: SavedRepository,
    copies: Mapping[str, str],
    writer: ArchiveWriter,
    temporary: Path,
) -> None:
    """Save what the history needs of Git LFS and what isn't in the Archive by now.

    `copies` has the path of each file of a Checkout in it, by SHA-256.
    """
    plan = saved.plan
    if plan.lfs is None:
        return
    into = saved.place_of(GIT_DIRECTORY)
    temporary.mkdir()
    result = save_lfs_objects(plan.lfs, copies, writer, temporary, into)
    saved.git_files |= {
        f"{GIT_DIRECTORY}/{name}": it for name, it in result.files.items()
    }
    if (problem := result.problem()) is not None:
        plan.problems.append(problem)
    try:
        number = plan.lfs.count_on_remote(copies)
    except GitError:
        return  # The Archive has everything that it should have.
    if number:
        plan.project.notes.append(on_remote_notice(number))


def _add_notices(backup: Backup, scan: CheckoutScan) -> None:
    """Add what the scan and git say. Copying has already dealt with single files."""
    files = {file.path for file in scan.files}
    backup.problems += [
        (scan, problem)
        for problem in scan.problems
        if problem.code != UNREADABLE or problem.path not in files
    ]
    backup.notes += [(scan, note) for note in scan.notes]
