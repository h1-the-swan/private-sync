"""Save one Project as an Archive on a Target."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path

from private_sync.archive import VANISHED, ArchiveName, ArchiveWriter, writing_archive
from private_sync.archive_documents import not_included_document, restore_document
from private_sync.backup_record import (
    MANIFEST,
    NOT_INCLUDED,
    RESTORE,
    BackedUpFile,
    Backup,
    checkout_directory,
    files_size,
    layers_through,
)
from private_sync.checkout import UNREADABLE, CheckoutScan, Notice, git_failure
from private_sync.config import Target, load_target
from private_sync.databases import databases_left_out
from private_sync.encryption import check_encryption
from private_sync.exclusive_run import AlreadyRunning, exclusive_run
from private_sync.git_crypt import has_keys, not_saved_notice, save_keys
from private_sync.git_directory_copy import GitDirectoryCopy, save_git_directory
from private_sync.git_history import (
    GitRecord,
    check_bundle,
    create_borrowing_repository,
    create_bundle,
    packed_refs,
    read_git_record,
    save_object_files,
)
from private_sync.git_status import GitError
from private_sync.history import HistoryForm, directory_size
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.lfs_objects import on_remote_notice, save_lfs_objects
from private_sync.manifest import manifest_document
from private_sync.object_files import PACKED_REFS
from private_sync.old_archives import delete_old_archives
from private_sync.paths import display_path
from private_sync.plan import Plan, plan_project
from private_sync.project import Project, resolve_project
from private_sync.repo_folder import (
    RepoFolders,
    check_home,
    check_machine,
    repo_folder,
)
from private_sync.report import format_size
from private_sync.saved_state import BUNDLE, GIT_DIRECTORY
from private_sync.state_saver import save_git_state
from private_sync.unpushed_history import (
    BundleHeader,
    needed_commits,
    read_bundle_header,
)

# What git says if the cache is full, or one of its processes was killed for using too
# much memory (9) or for making too large a file (25).
_CANNOT_WRITE = re.compile(
    "No space left on device|File too large|Disk quota exceeded|Read-only file system"
    r"|died of signal (?:9|25)\b"
)

MISSING_CHECKOUT = "missing-checkout"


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
    before_finishing: Callable[[], None] = lambda: None,
    should_stop: Callable[[], bool] = lambda: False,
    folders: RepoFolders | None = None,
) -> Backup:
    """Write a new Archive of a Project with every Layer up to the Cut-off.

    `target` is from `prepare_target`. Projects of the same run share `folders`.

    The Target is written to only once everything else is ready, and the content is
    known to have at most `max_size` bytes. `before_finishing` is called just before the
    Archive gets its name. After that, only a failing Target can stop it. Then old
    Archives are deleted if the Target has a number to keep and this Archive has no
    problems, for as long as `should_stop` returns False.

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
        with exclusive_run(root, outside_of=sources) as run:
            plan = plan_project(project, include_worktrees=include_worktrees)
            _check_size(plan, cut_off, max_size)
            plan, git, git_files = _save_usable_history(
                plan, cut_off, run.directory, include_worktrees=include_worktrees
            )
            _check_size(plan, cut_off, max_size, git_files)
            databases = databases_left_out(plan, cut_off)
            _check_directory(target)  # All this can take long enough to unmount it.
            with writing_archive(
                folder,
                name,
                target.public_key,
                run=run,
                before_finishing=before_finishing,
            ) as writer:
                backup = Backup(
                    plan,
                    cut_off,
                    machine,
                    include_worktrees,
                    writer.path,
                    writer.created,
                    databases,
                    git,
                )
                _write_content(
                    backup,
                    writer,
                    git_files,
                    run.directory,
                    is_encrypted=is_encrypted,
                )
            backup.size = writer.size
            if target.keep is not None and not backup.has_problems:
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
    return backup


def _check_directory(target: Target) -> None:
    if not target.path.is_dir():
        raise BackupError(
            f"the directory of the Target {target.name} doesn't exist: {target.path}. "
            "If it is on a drive, check that the drive is mounted"
        )


def _check_size(
    plan: Plan, cut_off: Layer, max_size: int | None, git_files: Path | None = None
) -> None:
    """Stop if the content is too large, with that of `git_files` once it is known.

    The estimated size of the history isn't used, because loose objects can take many
    times the space that they need in a bundle.
    """
    if max_size is None:
        return
    size = files_size(plan, cut_off)
    includes = ""
    includes_history = HISTORY in layers_through(cut_off)
    history = None
    if git_files is not None:
        history = directory_size(git_files) + plan.lfs_size(cut_off)
    elif plan.git_error is not None and includes_history:
        history = plan.history_size
    if history is not None:
        size += history
        includes = f", of which the history takes {format_size(history)}"
    elif plan.project.is_repository and includes_history:
        includes = ", not counting the history"
    if size > max_size:
        raise BackupError(
            f"the content up to {cut_off.name} has {format_size(size)} ({size:,} "
            f"bytes) before compression{includes}. That is more than --max-size, which "
            f"is {format_size(max_size)} ({max_size:,} bytes). `private-sync preview` "
            "shows what is large, and the size at every Cut-off"
        )


def _save_usable_history(
    plan: Plan, cut_off: Layer, temporary: Path, *, include_worktrees: bool
) -> tuple[Plan, GitRecord | None, Path | None]:
    """The same as `_save_history`, with the plan to go on with.

    If git fails, the Project may have changed since it was planned, so this tries once
    more with a new plan. After that, git can't use the repository.
    """
    error = plan.git_error
    for attempt in ("first", "second"):
        if error is not None:
            break
        directory = temporary / attempt
        directory.mkdir()
        try:
            return plan, *_save_history(plan, cut_off, directory)
        except GitError as exc:
            shutil.rmtree(directory)
            if not _is_about_repository(exc):
                raise BackupError(f"can't save the git history: {exc}") from exc
            error = exc if attempt == "second" else None
        plan = plan_project(
            plan.project,
            rules=plan.rules,
            include_worktrees=include_worktrees,
            git_error=error,
        )
        error = plan.git_error
    return plan, None, None


def _is_about_repository(error: GitError) -> bool:
    """False if git couldn't be run, was killed, or couldn't write to the cache."""
    was_ended = error.exit_code is None or error.exit_code < 0
    return not was_ended and not _CANNOT_WRITE.search(str(error))


def _save_history(
    plan: Plan, cut_off: Layer, temporary: Path
) -> tuple[GitRecord | None, Path | None]:
    """What git knows, and a directory with the files that hold it. Raises GitError."""
    if not plan.project.is_repository:
        return None, None
    includes_history = HISTORY in layers_through(cut_off)
    try:
        record = read_git_record(plan.project)
        if not includes_history:
            return record, None
        repository, git_files = temporary / "history.git", temporary / GIT_DIRECTORY
        written = temporary / "written.git"
        record.only_unpushed = plan.history_form is HistoryForm.UNPUSHED_COMMITS
        create_borrowing_repository(plan.project, record, repository, written)
        git_files.mkdir()
        save_git_state(plan, record, repository, written, git_files)
        if record.is_incomplete:
            project = plan.project
            save_object_files(project, record, repository, written, git_files)
        else:
            bundle = temporary / BUNDLE
            header = BundleHeader()
            if create_bundle(repository, record, bundle):
                check_bundle(bundle, record, temporary / "check.git", repository)
                header = read_bundle_header(bundle)
            if record.only_unpushed:
                needed = needed_commits(record.refs, record.required_refs, header)
                record.builds_on = sorted(needed.required)
                # A bundle leaves out the refs that lead to nothing else.
                (git_files / PACKED_REFS).write_bytes(packed_refs(record))
        return record, git_files
    except GitError:
        if not includes_history:
            return None, None  # The record would only add details to the documents.
        raise


def _write_content(
    backup: Backup,
    writer: ArchiveWriter,
    git_files: Path | None,
    temporary: Path,
    *,
    is_encrypted: bool,
) -> None:
    plan = backup.plan
    git_directory = plan.project.git_directory
    if git_directory is not None and backup.includes_history and not is_encrypted:
        if has_keys(git_directory):
            plan.project.notes.append(not_saved_notice())
    if plan.git_error is not None and backup.includes_history:
        assert git_directory is not None
        copy = GitDirectoryCopy(git_failure(plan.git_error).message)
        backup.git_copy = copy
        others = plan.project.separate_directories
        plan.problems += save_git_directory(
            git_directory, others, copy, writer, temporary, with_keys=is_encrypted
        )
    if git_files is not None:
        for name in _files_below(git_files):
            result = writer.copy(git_files, name, GIT_DIRECTORY)
            if result.notice is not None or result.saved is None:
                raise BackupError(f"the copy of {name} {result.notice.message}")
            backup.git_files[f"{GIT_DIRECTORY}/{name}"] = result.saved
        if git_directory is not None and is_encrypted:
            keys = save_keys(git_directory, writer)
            backup.git_files |= keys.files
            plan.problems += keys.problems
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
        if not scan.root.is_dir():
            message = "its directory went away while it was being saved"
            backup.problems.append((scan, Notice(MISSING_CHECKOUT, "", message)))
        _add_notices(backup, scan)
    if git_files is not None:
        _save_lfs_objects(backup, writer, temporary)
    writer.add_document(NOT_INCLUDED, not_included_document(backup))
    writer.add_document(MANIFEST, manifest_document(backup))


def _save_lfs_objects(backup: Backup, writer: ArchiveWriter, temporary: Path) -> None:
    """Save what the history needs of Git LFS and what isn't in the Archive by now."""
    plan = backup.plan
    if plan.lfs is None:
        return
    copies = {
        file.result.saved.sha256: f"{file.directory}/{file.scanned.path}"
        for file in backup.files
        if file.result.saved is not None and file.result.saved.sha256 is not None
    }
    result = save_lfs_objects(plan.lfs, copies, writer, temporary)
    backup.git_files |= result.files
    if (problem := result.problem()) is not None:
        plan.problems.append(problem)
    try:
        number = plan.lfs.count_on_remote(copies)
    except GitError:
        return  # The Archive has everything that it should have.
    if number:
        plan.project.notes.append(on_remote_notice(number))


def _files_below(directory: Path) -> list[str]:
    """The relative paths of all files and symlinks in a directory, sorted."""
    found = []
    for dirpath, dirnames, filenames in os.walk(directory):
        links = [name for name in dirnames if os.path.islink(f"{dirpath}/{name}")]
        found += [f"{dirpath}/{name}" for name in (*links, *filenames)]
    return sorted(os.path.relpath(path, directory) for path in found)


def _add_notices(backup: Backup, scan: CheckoutScan) -> None:
    """Add what the scan and git say. Copying has already dealt with single files."""
    files = {file.path for file in scan.files}
    backup.problems += [
        (scan, problem)
        for problem in scan.problems
        if problem.code != UNREADABLE or problem.path not in files
    ]
    backup.notes += [(scan, note) for note in scan.notes]
