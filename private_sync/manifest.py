"""The machine-readable description of an Archive, which it holds as manifest.json.

Its schema is `schemas/private-sync-manifest.schema.json`.
"""

from __future__ import annotations

import json

from private_sync import __version__
from private_sync.archive import SavedFile
from private_sync.backup_record import (
    BackedUpFile,
    Backup,
    SavedNested,
    SavedRepository,
)
from private_sync.checkout import Notice
from private_sync.git_directory_copy import GitDirectoryCopy
from private_sync.git_history import ExtraRef, GitRecord, Head, Stash
from private_sync.layers import ASSIGNMENT_RULES_VERSION
from private_sync.saved_state import BUNDLE, checkout_directory

# Raise the first number for a change that readers of older manifests can't handle.
SCHEMA_VERSION = "1.0"


def manifest_document(backup: Backup) -> str:
    # Escaping everything beyond ASCII keeps bytes in file names that aren't UTF-8.
    return json.dumps(_manifest(backup), indent=1, ensure_ascii=True) + "\n"


def _manifest(backup: Backup) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "private_sync_version": __version__,
        "assignment_rules_version": ASSIGNMENT_RULES_VERSION,
        "created": backup.created.isoformat().replace("+00:00", "Z"),
        "machine": backup.machine,
        "project": _project(backup, backup.plan.project.root.name),
        "cut_off": backup.cut_off.name,
        "layers": [layer.name for layer in backup.layers],
        "includes_worktrees": backup.include_worktrees,
        "rules": backup.plan.rules.text,
        **_repository(backup),
        "nested_repositories": [
            {
                "directory": nested.directory,
                "project": _project(nested, nested.plan.name),
                **_repository(nested),
            }
            for nested in backup.nested
        ],
        "files": [_file(file) for file in backup.files if file.result.saved],
        "problems": [
            *(_notice(None, problem) for problem in backup.plan.problems),
            *(
                _notice(checkout_directory(scan.worktree), problem)
                for scan, problem in backup.problems
            ),
        ],
        "notes": [
            *(_notice(None, note) for note in backup.plan.project.notes),
            *(
                _notice(checkout_directory(scan.worktree), note)
                for scan, note in backup.notes
            ),
        ],
    }


def _project(saved: SavedRepository, name: str) -> dict:
    project = saved.plan.project
    return {
        "name": name,
        "path": str(project.root),
        "kind": project.kind,
        "git_directory": project.git_directory and str(project.git_directory),
        "umask": None if saved.umask is None else f"{saved.umask:03o}",
    }


def _repository(saved: SavedRepository) -> dict:
    return {
        "checkouts": _checkouts(saved),
        "git": _git(saved, saved.git) if saved.git is not None else None,
        "git_directory_copy": _git_copy(saved.git_copy),
    }


def _checkouts(backup: SavedRepository) -> list[dict]:
    """Every Checkout git knows of, also those whose files aren't in the Archive."""
    project = backup.plan.project
    included = {scan.worktree: scan.directory for scan in backup.plan.checkouts}
    found = [
        *((item.worktree, item.path, "included") for item in project.checkouts),
        *((item.worktree, item.path, "missing") for item in project.missing),
    ]
    checkouts = []
    for worktree, path, state in sorted(found, key=lambda item: item[0] or ""):
        if state == "included" and worktree not in included:
            state = "left-out"
        directory = checkout_directory(worktree)
        if isinstance(backup, SavedNested):
            directory = included.get(worktree)
        head = None
        refs: list[ExtraRef] = []
        if backup.git is not None:
            refs = backup.git.checkout_refs.get(worktree, [])
            heads = backup.git.worktree_heads
            head = backup.git.head if worktree is None else heads.get(worktree)
        checkouts.append(
            {
                "directory": directory,
                "worktree": worktree,
                "path": None if path is None else str(path),
                "state": state,
                "head": None if head is None else _head(head),
                "extra_refs": [
                    {
                        "saved_as": ref.saved_as,
                        "object": ref.object_id,
                        "stands_for": ref.stands_for,
                    }
                    for ref in refs
                ],
            }
        )
    return checkouts


def _git(backup: SavedRepository, git: GitRecord) -> dict:
    bundle = backup.bundle
    return {
        "object_format": git.object_format,
        "head": _head(git.head),
        "refs": [{"name": name, "object": git.refs[name]} for name in sorted(git.refs)],
        "symbolic_refs": [
            {"name": name, "target": target}
            for name, target in sorted(git.symbolic_refs.items())
        ],
        "remotes": [
            {"name": name, "url": url} for name, url in sorted(git.remotes.items())
        ],
        "stashes": [_stash(stash) for stash in git.stashes],
        "settings_without_secrets": git.without_secrets,
        "is_shallow": git.is_shallow,
        "is_partial": git.is_partial,
        "only_unpushed": git.only_unpushed,
        "leaves_out_pushed": git.leaves_out_pushed,
        "promisors": git.promisors,
        "bundle": bundle
        and {"path": BUNDLE, "size": bundle.size, "sha256": bundle.sha256},
        "files": _git_files(
            {path: saved for path, saved in backup.git_files.items() if path != BUNDLE}
        ),
    }


def _git_copy(copy: GitDirectoryCopy | None) -> dict | None:
    if copy is None:
        return None
    return {
        "reason": copy.reason,
        "without_secrets": copy.without_secrets,
        "files": _git_files(copy.files),
    }


def _git_files(files: dict[str, SavedFile]) -> list[dict]:
    return [{"path": path, **_saved(saved)} for path, saved in sorted(files.items())]


def _stash(stash: Stash) -> dict:
    return {
        "commit": stash.commit,
        "saved_as": stash.saved_as,
        "message": stash.message,
        "name": stash.name,
        "email": stash.email,
        "date": stash.date,
    }


def _head(head: Head) -> dict:
    return {"branch": head.branch, "commit": head.commit, "saved_as": head.saved_as}


def _file(file: BackedUpFile) -> dict:
    saved, assignment = file.result.saved, file.scanned.assignment
    assert saved is not None
    return {
        "path": f"{file.directory}/{file.scanned.path}",
        "layer": assignment.layer,
        "reason": assignment.reason,
        "rule": assignment.rule,
        "rule_line": assignment.rule_line,
        **_saved(saved),
    }


def _saved(file: SavedFile) -> dict:
    return {
        "size": file.size,
        "sha256": file.sha256,
        "link_target": file.target,
    }


def _notice(directory: str | None, notice: Notice) -> dict:
    return {
        "code": notice.code,
        "checkout": directory,
        "path": notice.path or None,
        "message": notice.message,
    }
