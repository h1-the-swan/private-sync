"""Save one Project as an Archive on a Target."""

from __future__ import annotations

import os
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
from private_sync.git_history import (
    GitRecord,
    create_borrowing_repository,
    create_bundle,
    read_git_record,
)
from private_sync.git_status import GitError, filtered_files
from private_sync.history import directory_size
from private_sync.layers import HISTORY, LAYERS, Layer
from private_sync.manifest import manifest_document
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

FILTERED_FILES = "filtered-files"
MISSING_CHECKOUT = "missing-checkout"

_MAX_NAMES = 5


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
            git, git_files = _save_history(plan, cut_off, run.directory)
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
                _write_content(backup, writer, git_files)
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
    if git_files is not None:
        history = directory_size(git_files)
        size += history
        includes = f", of which the history takes {format_size(history)}"
    elif plan.project.is_repository and HISTORY in layers_through(cut_off):
        includes = ", not counting the history"
    if size > max_size:
        raise BackupError(
            f"the content up to {cut_off.name} has {format_size(size)} ({size:,} "
            f"bytes) before compression{includes}. That is more than --max-size, which "
            f"is {format_size(max_size)} ({max_size:,} bytes). `private-sync preview` "
            "shows what is large, and the size at every Cut-off"
        )


def _save_history(
    plan: Plan, cut_off: Layer, temporary: Path
) -> tuple[GitRecord | None, Path | None]:
    """What git knows, and a directory with the files that hold it."""
    if not plan.project.is_repository:
        return None, None
    includes_history = HISTORY in layers_through(cut_off)
    try:
        record = read_git_record(plan.project)
        if not includes_history:
            return record, None
        repository, git_files = temporary / "history.git", temporary / GIT_DIRECTORY
        written = temporary / "written.git"
        create_borrowing_repository(plan.project, record, repository, written)
        git_files.mkdir()
        save_git_state(plan, record, repository, written, git_files)
        create_bundle(repository, record, temporary / BUNDLE)
        return record, git_files
    except GitError as exc:
        if not includes_history:
            return None, None  # The record would only add details to the documents.
        raise BackupError(f"can't save the git history: {exc}") from exc


def _write_content(
    backup: Backup, writer: ArchiveWriter, git_files: Path | None
) -> None:
    if git_files is not None:
        for name in _files_below(git_files):
            result = writer.copy(git_files, name, GIT_DIRECTORY)
            if result.notice is not None or result.saved is None:
                raise BackupError(f"the copy of {name} {result.notice.message}")
            backup.git_files[f"{GIT_DIRECTORY}/{name}"] = result.saved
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
    writer.add_document(NOT_INCLUDED, not_included_document(backup))
    writer.add_document(MANIFEST, manifest_document(backup))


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
    if not backup.includes_history:
        return
    in_history = [
        file.path for file in scan.files if file.assignment.layer == HISTORY.name
    ]
    try:
        filtered = filtered_files(scan.root, in_history) if in_history else []
    except GitError as exc:
        backup.problems.append((scan, git_failure(exc)))
        return
    if filtered:
        names = ", ".join(map(display_path, filtered[:_MAX_NAMES]))
        if len(filtered) > _MAX_NAMES:
            names += f" and {len(filtered) - _MAX_NAMES:,} more"
        message = (
            "tracked files that go through a git filter, such as Git LFS, aren't "
            f"saved yet, only what git stores in their place: {names}"
        )
        backup.problems.append((scan, Notice(FILTERED_FILES, "", message)))
