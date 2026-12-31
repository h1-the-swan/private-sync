from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, NoReturn, TextIO

from private_sync.archive_reader import ArchiveError
from private_sync.archive_report import (
    render_comparison,
    render_restoration,
    render_restored_files,
    render_verification,
)
from private_sync.backup import BackupError, LowSpace, create_backup, prepare_target
from private_sync.backup_record import Backup
from private_sync.compare import compare_archive
from private_sync.config import ConfigError, Target
from private_sync.encryption import EncryptionError, create_key_file, without_keys
from private_sync.errors import (
    INTERNAL_ERROR,
    INTERRUPTED,
    OLD_USAGE,
    USAGE,
    CodedError,
)
from private_sync.explain import explain_path
from private_sync.git_status import hide_credentials
from private_sync.json_output import (
    error_document,
    error_entry,
    explanation_document,
    preview_document,
    preview_entry,
    previews_document,
)
from private_sync.layers import LAYERS
from private_sync.old_usage import replacement_message
from private_sync.paths import display_path, printable
from private_sync.plan import plan_project
from private_sync.preview import DEFAULT_LARGEST_TOP, DEFAULT_TOP, preview_plan
from private_sync.project import Project
from private_sync.quantities import format_size, parse_size
from private_sync.repo_folder import RepoFolders, default_machine
from private_sync.report import (
    old_archives_lines,
    render_backup,
    render_explanation,
    render_key_pair,
    render_preview,
    render_short_preview,
)
from private_sync.restore import restore_archive
from private_sync.restore_files import restore_files
from private_sync.rules import read_rules
from private_sync.several_projects import (
    Result,
    find_projects,
    work_on_each,
)
from private_sync.stop_signals import Stopped, StopSignals, stop_signals
from private_sync.summary_report import (
    BackupTotals,
    PreviewTotals,
    render_backup_summary,
    render_preview_summary,
)
from private_sync.verify import verify_archive


def _open_standard_streams() -> None:
    """Let files that are opened later not take the numbers of closed streams.

    Otherwise an Archive could be what a child process has as its stdout or stderr.
    """
    descriptor = os.open(os.devnull, os.O_RDWR)
    while descriptor <= 2:
        os.set_inheritable(descriptor, True)
        descriptor = os.dup(descriptor)
    os.close(descriptor)


def _configure_logging(verbose_count: int) -> None:
    level = logging.WARNING
    if verbose_count == 1:
        level = logging.INFO
    elif verbose_count >= 2:
        level = logging.DEBUG

    logging.basicConfig(
        level=level,
        format="%(levelname)s %(name)s: %(message)s",
    )


def _print(text: str) -> None:
    """Print text, escaping characters that the output's encoding doesn't have."""
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, "backslashreplace").decode(encoding), end="")


def _try_to_print(text: str) -> bool:
    """Print text now. False if that isn't possible, such as to a closed pipe."""
    if sys.stdout is None:
        return False
    try:
        _print(text)
        sys.stdout.flush()
    except (OSError, ValueError):
        _discard(sys.stdout)
        return False
    return True


def _report(message: str) -> None:
    """Print a message to stderr. A closed terminal must not change the exit code."""
    if sys.stderr is None:
        return
    try:
        print(f"private-sync: {message}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        _discard(sys.stderr)


def _discard(stream: TextIO) -> None:
    """Drop what a stream still holds, or Python would fail to write it at exit."""
    with suppress(OSError, ValueError):
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, stream.fileno())
        os.close(null)


def _count(text: str) -> int:
    if not text.isdecimal():
        raise argparse.ArgumentTypeError(f"{text!r} isn't a whole number from 0 up")
    return int(text)


def _size(text: str) -> int:
    try:
        return parse_size(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


class _UsageError(CodedError):
    """The command line is wrong. `parser` is the one that refused it."""

    def __init__(self, message: str, code: str, parser: _Parser) -> None:
        super().__init__(message, code)
        self.parser = parser


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message, USAGE, self)


def _asks_for_json(argv: list[str]) -> bool:
    """Whether `--json` is there, also shortened as argparse allows, without parsing
    the rest, which may be wrong."""
    options = argv[: argv.index("--")] if "--" in argv else argv
    names = [option.partition("=")[0] for option in options]
    return any(len(name) > 2 and "--json".startswith(name) for name in names)


@dataclass(frozen=True)
class _Report:
    """What a command prints, and its exit code. `instead` is for stderr if standard
    output can't take the text."""

    text: str
    code: int
    instead: str = "can't print to standard output"


class _Undescribed(Exception):
    """The work of a command is done, but describing it failed with the cause. The
    message says what is there."""


def _render(render: Callable[[Any], str], result: object, done: str) -> str:
    try:
        return render(result)
    except Exception as exc:
        raise _Undescribed(done) from exc


def _guarded(
    run: Callable[[argparse.Namespace], int], failure: str = ""
) -> Callable[[argparse.Namespace], int]:
    """A command that exits with 2 after any error, and says what `failure` means.

    Python would exit with 1, which stands for work that is done but has a problem.
    """

    def guarded(args: argparse.Namespace) -> int:
        try:
            return run(args)
        except _Undescribed as exc:
            assert exc.__cause__ is not None
            _report_error(exc.__cause__, f"error: {exc}, but can't be described: ")
        except (Exception, Stopped) as exc:
            _report_error(exc, f"error: {failure}")
        return 2

    return guarded


def _as_text(
    report: Callable[[argparse.Namespace], _Report], failure: str = ""
) -> Callable[[argparse.Namespace], int]:
    """A command that prints what `report` returns, or its error."""

    def run(args: argparse.Namespace) -> int:
        found = report(args)
        if not _try_to_print(found.text):
            _report(found.instead)
        return found.code

    return _guarded(run, failure)


def _report_as_json(argv: list[str]) -> int:
    """Print one JSON document, whatever happens."""
    try:
        args = _parse_arguments(argv)
        _configure_logging(args.verbose)
        found = args.report(args)
    except CodedError as exc:
        found = _Report(error_document(exc.code, str(exc)), 2)
    except KeyboardInterrupt:
        text = error_document(INTERRUPTED, "stopped before it was done")
        found = _Report(text, 2)
    except Exception as exc:
        found = _Report(error_document(INTERNAL_ERROR, _unexpected(exc)), 2)
    if not _try_to_print(found.text):
        _report(found.instead)
    return found.code


def _unexpected(error: Exception) -> str:
    """The message for a JSON document. The details go to stderr."""
    _report_error(error, "error: ")
    return f"unexpected {type(error).__name__}, with details on standard error"


def _preview(args: argparse.Namespace) -> _Report:
    if args.multi_project:
        return _previews_as_json(args)
    rules = read_rules(args.rules) if args.rules is not None else None
    plan = plan_project(args.project, rules=rules, include_worktrees=args.worktrees)
    preview = preview_plan(plan, top=args.top)
    text = preview_document(preview) if args.json else render_preview(preview)
    return _Report(text, 1 if plan.has_problems else 0)


def _previews_as_json(args: argparse.Namespace) -> _Report:
    found = find_projects(args.project)
    entries: list[dict] = []

    def work(project: Project, signals: StopSignals) -> None:
        plan = plan_project(project, include_worktrees=args.worktrees)
        entries.append(preview_entry(preview_plan(plan, top=args.top)))

    def add_error(path: Path, error: Exception) -> None:
        if isinstance(error, CodedError):
            entries.append(error_entry(path, error.code, str(error)))
        else:
            entries.append(error_entry(path, INTERNAL_ERROR, _unexpected(error)))

    _, stopped = work_on_each(found, work, add_error)
    if stopped:
        raise CodedError(f"{stopped} before it was done", INTERRUPTED)
    previews = [entry["preview"] for entry in entries]
    has_problems = any(preview["has_problems"] for preview in previews if preview)
    top = DEFAULT_TOP if args.top is None else args.top
    text = previews_document(found, entries, has_problems=has_problems, top=top)
    return _Report(text, 2 if None in previews else int(has_problems))


def _preview_each(args: argparse.Namespace) -> int:
    """Print a short preview of every Project as soon as it is done, and a summary."""
    found = find_projects(args.project)

    def work(project: Project, signals: StopSignals) -> PreviewTotals:
        plan = plan_project(project, include_worktrees=args.worktrees)
        preview = preview_plan(plan, top=args.top)
        if not _try_to_print(f"{render_short_preview(preview)}\n"):
            raise Stopped("stopped, because its output can't be printed")
        return PreviewTotals.of(preview)

    def report_error(path: Path, error: Exception) -> None:
        _report_error(error, f"error: {display_path(str(path))}: ")

    results, stopped = work_on_each(found, work, report_error)
    _try_to_print(render_preview_summary(found, results, _describe, stopped))
    return _exit_code(results)


def _explain(args: argparse.Namespace) -> _Report:
    explanation = explain_path(args.path, args.project)
    if args.json:
        text = explanation_document(explanation)
    else:
        text = render_explanation(explanation)
    return _Report(text, 1 if explanation.problems else 0)


def _keygen(args: argparse.Namespace) -> _Report:
    public_key = create_key_file(args.output)
    render = partial(render_key_pair, args.output)
    place = display_path(str(args.output))
    return _Report(_render(render, public_key, f"the key is in {place}"), 0)


_NOTHING_SAVED = "nothing was saved: "
_EXPECTED_ERRORS = (
    ArchiveError,
    BackupError,
    CodedError,
    ConfigError,
    EncryptionError,
    Stopped,
)


def _describe(error: BaseException) -> str:
    message = str(error)
    if not isinstance(error, _EXPECTED_ERRORS):
        message = f"unexpected {type(error).__name__}: {message}"
    return printable(hide_credentials(without_keys(message)))


def _report_error(error: BaseException, start: str) -> None:
    """Print an error, with the details of one that nobody expected."""
    details = ""
    if not isinstance(error, _EXPECTED_ERRORS):
        trace = "".join(traceback.format_exception(error))
        shown = printable(hide_credentials(without_keys(trace)))
        details = f"{shown}private-sync: "
    _report(f"{details}{start}{_describe(error)}")


def _warn_of_low_space(found: LowSpace) -> None:
    _report(
        f"warning: the Archive of {display_path(str(found.root))} may not fit on the "
        f"Target. Its estimated size is about {format_size(found.estimate)}, and "
        f"{format_size(found.free)} are free. The backup goes on, because the estimate "
        "can be too high"
    )


def _save(
    args: argparse.Namespace,
    project: Path | Project,
    target: Target,
    signals: StopSignals,
    folders: RepoFolders | None = None,
) -> Backup:
    return create_backup(
        project,
        target,
        machine=args.machine,
        cut_off=next(layer for layer in LAYERS if layer.name == args.through),
        include_worktrees=args.worktrees,
        max_size=args.max_size,
        warn_of_low_space=_warn_of_low_space,
        before_finishing=signals.postpone,
        should_stop=lambda: signals.received is not None,
        folders=folders,
    )


def _backup(args: argparse.Namespace) -> _Report:
    with stop_signals() as signals:
        target = prepare_target(args.to, args.machine)
        backup = _save(args, args.project, target, signals)
    return _report_backup(backup)


def _backup_each(args: argparse.Namespace) -> int:
    """Back up every Project, and print a summary at the end."""
    with stop_signals():
        target = prepare_target(args.to, args.machine)
        found = find_projects(args.project)
    folders = RepoFolders()
    all_printed = True

    def work(project: Project, signals: StopSignals) -> BackupTotals:
        nonlocal all_printed
        backup = _save(args, project, target, signals, folders)
        try:
            report = _report_backup(backup)
            if not _try_to_print(f"{report.text}\n"):
                _report(report.instead)
                all_printed = False
        except _Undescribed as exc:  # The Archive is there all the same.
            assert exc.__cause__ is not None
            _report_error(exc.__cause__, f"{exc}, but can't be described: ")
        return BackupTotals.of(backup)

    def report_error(path: Path, error: Exception) -> None:
        place = display_path(str(path))
        _report_error(error, f"error: nothing was saved of {place}: ")

    results, stopped = work_on_each(found, work, report_error)
    summary = render_backup_summary(found, results, _describe, stopped)
    if not (all_printed and _try_to_print(summary)):
        _report(f"can't print to standard output. This is the summary:\n{summary}")
    return _exit_code(results)


def _exit_code(results: Sequence[Result]) -> int:
    """The highest code of all Projects, where one that wasn't done counts as 2."""
    if any(result.done is None for result in results):
        return 2
    return int(any(it.done.problems for it in results))


def _report_backup(backup: Backup) -> _Report:
    place = display_path(str(backup.path))
    problems = " There were problems." if backup.has_problems else ""
    return _Report(
        _render(render_backup, backup, f"the Archive is saved in {place}"),
        1 if backup.has_problems else 0,
        f"can't print the summary, but the Archive was saved: {place}{problems}"
        + "".join(f"\n{line}" for line in old_archives_lines(backup.old_archives)),
    )


def _verify(args: argparse.Namespace) -> _Report:
    with stop_signals():
        verification = verify_archive(args.archive, args.key, args.history_from)
    text = _render(render_verification, verification, "the Archive was checked")
    return _Report(text, 1 if verification.has_problems else 0)


def _restore(args: argparse.Namespace) -> _Report:
    where = (args.archive, args.directory, args.key)
    with stop_signals() as signals:
        if args.only:
            restored = restore_files(
                *where, args.only, before_finishing=signals.postpone
            )
        else:
            restored = restore_archive(
                *where, bases=args.history_from, before_finishing=signals.postpone
            )
        text = _render(
            render_restored_files if args.only else render_restoration,
            restored,
            f"everything is in {display_path(str(args.directory))}",
        )
    return _Report(text, 1 if restored.has_problems else 0)


def _compare(args: argparse.Namespace) -> _Report:
    with stop_signals():
        comparison = compare_archive(args.archive, args.project, args.key)
    text = _render(render_comparison, comparison, "the Archive was compared")
    return _Report(text, 1 if comparison.has_problems else 0)


def _add_multi_project(command: argparse.ArgumentParser, does: str) -> None:
    command.add_argument(
        "--multi-project",
        action="store_true",
        help=f"{does} every git repository found below the directory given as "
        "`project`, each Project once, with a summary at the end. If one fails, the "
        "others still run, and the exit code is the highest of all",
    )


def _add_archive_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("archive", type=Path, help="the file of an Archive")
    command.add_argument(
        "--key",
        type=Path,
        metavar="FILE",
        help="the file with the private key. An unencrypted Archive needs none",
    )


def _add_history_from(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--history-from",
        type=Path,
        action="append",
        default=[],
        metavar="REPO",
        help="a clone on this machine, or a directory with several, for the commits "
        "and files that an Archive leaves out because they are on a remote. That is so "
        "for nested repositories, and can be for the Project's own history. Can be "
        "repeated. Nothing in a clone is changed",
    )


def main(argv: list[str] | None = None) -> int:
    _open_standard_streams()
    argv = sys.argv[1:] if argv is None else argv
    if _asks_for_json(argv):
        return _report_as_json(argv)
    try:
        args = _parse_arguments(argv)
    except _UsageError as exc:
        exc.parser.print_usage(sys.stderr)
        exc.parser.exit(2, f"{exc.parser.prog}: error: {_describe(exc)}\n")
    except Exception as exc:
        _report_error(exc, "error: ")
        return 2
    _configure_logging(args.verbose)
    return args.run(args)


def _parse_arguments(argv: list[str]) -> argparse.Namespace:
    """Raises _UsageError, and SystemExit after printing help."""
    parser = _Parser(
        prog="private-sync",
        description="Save a whole Project as dated, encrypted Archives.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase logging verbosity (-v, -vv).",
    )
    # Each command's parser sets `run`, a function from the parsed arguments to the exit
    # code, with `set_defaults`. It goes through `_guarded`. One with `--json` also sets
    # `report`, which returns the document to print.
    commands = parser.add_subparsers(
        title="commands", dest="command", metavar="COMMAND", required=True
    )
    preview = commands.add_parser(
        "preview",
        help="show the size of each Layer of a Project",
        description="Show the size of each Layer of a Project. Changes nothing.",
        epilog="Exit codes: 0, a backup would be complete; 1, the preview shows a "
        "problem that would leave a backup incomplete; 2, there is nothing to show.",
    )
    preview.add_argument(
        "project",
        type=Path,
        help="any Checkout of a git repository, a bare repository or a plain directory",
    )
    preview.add_argument(
        "--no-worktrees",
        dest="worktrees",
        action="store_false",
        help="leave out the files of linked worktrees",
    )
    _add_multi_project(preview, "preview")
    preview.add_argument(
        "--rules",
        metavar="FILE",
        help="use the Rules in FILE, or from standard input for `-`, in place of the "
        "Project's own. Not with --multi-project",
    )
    preview.add_argument(
        "--top",
        type=_count,
        metavar="N",
        help="show at most N large files and directories, and N of the largest in each "
        f"Layer (default: {DEFAULT_TOP}, and {DEFAULT_LARGEST_TOP} in each Layer)",
    )
    _add_json(preview)
    preview.set_defaults(run=_as_text(_preview), report=_preview)

    explain = commands.add_parser(
        "explain",
        help="show the Layer of one path, and why",
        description="Show the Layer of a file, or of the files in a directory, and the "
        "Rule or other reason that put it there. Changes nothing.",
        epilog="Exit codes: 0, the path is explained; 1, it is explained, but has a "
        "problem that would leave a backup incomplete; 2, it can't be explained.",
    )
    explain.add_argument("path", type=Path, help="a file or directory in a Project")
    explain.add_argument(
        "--project",
        type=Path,
        metavar="DIR",
        help="the Project to look at. The default is the nearest git repository, or "
        "else the nearest directory with a Rules file",
    )
    _add_json(explain)
    explain.set_defaults(run=_as_text(_explain), report=_explain)

    keygen = commands.add_parser(
        "keygen",
        help="create the key pair for encrypting Archives",
        description="Write a new private key to a file, and print its public key and "
        "the line for the config file.",
    )
    keygen.add_argument(
        "--output",
        type=Path,
        required=True,
        metavar="FILE",
        help="where to write the private key. An existing file is never replaced",
    )
    keygen.set_defaults(run=_as_text(_keygen))

    backup = commands.add_parser(
        "backup",
        help="save a Project as one encrypted Archive",
        description="Write a new Archive of a Project to a Target from the config "
        "file. Changes nothing in the Project.",
        epilog="Exit codes: 0, everything asked for was saved; 1, an Archive was "
        "saved, but a problem leaves it incomplete; 2, nothing was saved.",
    )
    backup.add_argument(
        "project",
        type=Path,
        help="any Checkout of a git repository, a bare repository or a plain directory",
    )
    backup.add_argument(
        "--to", required=True, metavar="TARGET", help="the name of a Target"
    )
    backup.add_argument(
        "--through",
        choices=[layer.name for layer in LAYERS],
        default=LAYERS[-1].name,
        metavar="LAYER",
        help="the last Layer to include: %(choices)s. The default is all of them",
    )
    backup.add_argument(
        "--max-size",
        type=_size,
        metavar="SIZE",
        help="save nothing if the content has more than SIZE before compression, such "
        "as 500MB or 1.5GB. The units are those of `preview`. With --multi-project, "
        "this is the limit for each Project",
    )
    backup.add_argument(
        "--no-worktrees",
        dest="worktrees",
        action="store_false",
        help="leave out the files of linked worktrees",
    )
    _add_multi_project(backup, "back up")
    backup.add_argument(
        "--machine",
        default=default_machine(),
        metavar="NAME",
        help="the name of this Machine on the Target (default: %(default)s)",
    )
    backup.set_defaults(run=_as_text(_backup, _NOTHING_SAVED))

    verify = commands.add_parser(
        "verify",
        help="check that an Archive is intact",
        description="Unpack an Archive to a temporary directory, compare every file "
        "with the manifest, and rebuild and check the git history. Nothing is kept.",
        epilog="Exit codes: 0, the Archive is intact; 1, it is intact, but a problem "
        "when it was saved leaves it incomplete; 2, it is damaged or can't be checked.",
    )
    _add_archive_arguments(verify)
    _add_history_from(verify)
    verify.set_defaults(run=_as_text(_verify, "not verified: "))

    restore = commands.add_parser(
        "restore",
        help="rebuild a Project from an Archive",
        description="Rebuild the Project in an Archive in an empty directory: its main "
        "checkout, linked worktrees and private files. With --only, unpack just the "
        "files you name.",
        epilog="Exit codes: 0, everything asked for was restored; 1, it was restored, "
        "but a problem when it was saved leaves the Archive incomplete, or something "
        "couldn't be put back as it was; 2, nothing was restored.",
    )
    _add_archive_arguments(restore)
    restore.add_argument(
        "directory",
        type=Path,
        help="an empty directory, or a new one, for the Project's directories",
    )
    restore.add_argument(
        "--only",
        action="append",
        metavar="PATH",
        help="unpack only this file or directory, as plain files without a repository. "
        "PATH is the one in the Archive, such as main/notes.txt, as `compare` prints "
        "it. Can be repeated",
    )
    _add_history_from(restore)
    restore.set_defaults(run=_as_text(_restore, "nothing was restored: "))

    compare = commands.add_parser(
        "compare",
        help="list what an Archive has that a Project here doesn't",
        description="List the commits, unsaved edits and private files in an Archive "
        "that are missing or different in a Project on this machine, as after working "
        "on another one. Changes nothing in the Project, and merges nothing.",
        epilog="Exit codes: 0, the Archive was compared, whether or not there are "
        "differences; 1, it was, but the list may lack something or have too much, "
        "because of a problem when the Archive was saved, or something here that can't "
        "be read; 2, it couldn't be compared.",
    )
    _add_archive_arguments(compare)
    compare.add_argument(
        "project",
        type=Path,
        help="any Checkout of the Project here. Its name and place don't matter",
    )
    compare.set_defaults(run=_as_text(_compare, "not compared: "))

    message = replacement_message(argv, commands.choices)
    if message is not None:
        raise _UsageError(message, OLD_USAGE, parser)
    args = parser.parse_args(argv)
    if args.command == "preview" and args.multi_project and args.rules is not None:
        preview.error("--rules is for one Project, so it can't go with --multi-project")
    if args.command == "restore" and args.only and args.history_from:
        restore.error("--only restores no history, so it can't go with --history-from")
    if args.command == "preview" and args.multi_project:
        args.run = _guarded(_preview_each)
    if args.command == "backup" and args.multi_project:
        args.run = _guarded(_backup_each, _NOTHING_SAVED)
    return args


def _add_json(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--json",
        action="store_true",
        help="print one JSON document, also for an error. Its schema is "
        "schemas/private-sync-output.schema.json",
    )
