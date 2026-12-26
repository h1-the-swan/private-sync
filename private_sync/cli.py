from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import NoReturn, TextIO

from private_sync.archive_reader import ArchiveError
from private_sync.archive_report import render_restoration, render_verification
from private_sync.backup import BackupError, create_backup
from private_sync.config import ConfigError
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
    explanation_document,
    preview_document,
)
from private_sync.layers import LAYERS
from private_sync.old_usage import replacement_message
from private_sync.paths import display_path, printable
from private_sync.plan import plan_project
from private_sync.preview import preview_plan
from private_sync.project import ProjectError
from private_sync.repo_folder import default_machine
from private_sync.report import (
    old_archives_lines,
    parse_size,
    render_backup,
    render_explanation,
    render_key_pair,
    render_preview,
)
from private_sync.restore import restore_archive
from private_sync.rules import RulesError, read_rules
from private_sync.stop_signals import Stopped, stop_signals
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


def _as_text(report: Callable[..., tuple[str, int]]) -> Callable[..., int]:
    """A command that prints what `report` returns, or its error."""

    def run(args: argparse.Namespace) -> int:
        try:
            text, code = report(args)
        except CodedError as exc:
            print(f"private-sync: error: {without_keys(str(exc))}", file=sys.stderr)
            return 2
        _print(text)
        return code

    return run


def _report_as_json(argv: list[str]) -> int:
    """Print one JSON document, whatever happens."""
    try:
        args = _parse_arguments(argv)
        _configure_logging(args.verbose)
        text, code = args.report(args)
    except CodedError as exc:
        text, code = error_document(exc.code, str(exc)), 2
    except KeyboardInterrupt:
        text, code = error_document(INTERRUPTED, "stopped before it was done"), 2
    except Exception as exc:
        details = hide_credentials(without_keys(traceback.format_exc()))
        print(details, file=sys.stderr, end="")
        message = f"unexpected {type(exc).__name__}, with details on standard error"
        text, code = error_document(INTERNAL_ERROR, message), 2
    _print(text)
    return code


def _preview(args: argparse.Namespace) -> tuple[str, int]:
    rules = read_rules(args.rules) if args.rules is not None else None
    plan = plan_project(args.project, rules=rules, include_worktrees=args.worktrees)
    preview = preview_plan(plan, top=args.top)
    text = preview_document(preview) if args.json else render_preview(preview)
    return text, 1 if plan.has_problems else 0


def _explain(args: argparse.Namespace) -> tuple[str, int]:
    explanation = explain_path(args.path, args.project)
    if args.json:
        text = explanation_document(explanation)
    else:
        text = render_explanation(explanation)
    return text, 1 if explanation.problems else 0


def _keygen(args: argparse.Namespace) -> int:
    try:
        public_key = create_key_file(args.output)
    except EncryptionError as exc:
        print(f"private-sync: error: {without_keys(str(exc))}", file=sys.stderr)
        return 2
    _print(render_key_pair(args.output, public_key))
    return 0


def _backup(args: argparse.Namespace) -> int:
    try:
        with stop_signals() as signals:
            backup = create_backup(
                args.project,
                args.to,
                machine=args.machine,
                cut_off=next(layer for layer in LAYERS if layer.name == args.through),
                include_worktrees=args.worktrees,
                max_size=args.max_size,
                before_finishing=signals.postpone,
                should_stop=lambda: signals.received is not None,
            )
    except (
        BackupError,
        ConfigError,
        EncryptionError,
        ProjectError,
        RulesError,
        Stopped,
    ) as exc:
        message = hide_credentials(without_keys(str(exc)))
        _report(f"error: nothing was saved: {message}")
        return 2
    except Exception as exc:
        # Python would exit with 1, which stands for an Archive with a problem.
        message = f"error: nothing was saved: unexpected {type(exc).__name__}: {exc}"
        details = f"{traceback.format_exc()}private-sync: {message}"
        _report(hide_credentials(without_keys(details)))
        return 2
    if not _try_to_print(render_backup(backup)):
        place = display_path(str(backup.path))
        problems = " There were problems." if backup.has_problems else ""
        _report(
            f"can't print the summary, but the Archive was saved: {place}{problems}"
            + "".join(f"\n{line}" for line in old_archives_lines(backup.old_archives))
        )
    return 1 if backup.has_problems else 0


def _verify(args: argparse.Namespace) -> int:
    try:
        verification = verify_archive(args.archive, args.key)
    except (ArchiveError, EncryptionError) as exc:
        message = without_keys(printable(str(exc)))
        print(f"private-sync: error: not verified: {message}", file=sys.stderr)
        return 2
    _print(render_verification(verification))
    return 1 if verification.has_problems else 0


def _restore(args: argparse.Namespace) -> int:
    try:
        restoration = restore_archive(args.archive, args.directory, args.key)
    except (ArchiveError, EncryptionError) as exc:
        message = without_keys(printable(str(exc)))
        print(f"private-sync: error: nothing was restored: {message}", file=sys.stderr)
        return 2
    _print(render_restoration(restoration))
    return 1 if restoration.has_problems else 0


def _add_archive_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("archive", type=Path, help="the file of an Archive")
    command.add_argument(
        "--key",
        type=Path,
        metavar="FILE",
        help="the file with the private key. An unencrypted Archive needs none",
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
        exc.parser.exit(2, f"{exc.parser.prog}: error: {exc}\n")
    _configure_logging(args.verbose)
    return args.run(args)


def _parse_arguments(argv: list[str]) -> argparse.Namespace:
    """Raises _UsageError, and SystemExit after printing help."""
    parser = _Parser(
        prog="private-sync",
        description="Save a whole Project as dated, encrypted Archives.",
        epilog="This version is still being built. More commands are coming.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase logging verbosity (-v, -vv).",
    )
    # Each command's parser sets `run`, a function from the parsed arguments to the exit
    # code, with `set_defaults`. One with `--json` also sets `report`, which returns the
    # text to print and the exit code.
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
    preview.add_argument(
        "--rules",
        metavar="FILE",
        help="use the Rules in FILE, or from standard input for `-`, in place of the "
        "Project's own",
    )
    preview.add_argument(
        "--top",
        type=_count,
        default=10,
        metavar="N",
        help="show at most N large files and directories (default: %(default)s)",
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
    keygen.set_defaults(run=_keygen)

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
        "as 500MB or 1.5GB. The units are those of `preview`",
    )
    backup.add_argument(
        "--no-worktrees",
        dest="worktrees",
        action="store_false",
        help="leave out the files of linked worktrees",
    )
    backup.add_argument(
        "--machine",
        default=default_machine(),
        metavar="NAME",
        help="the name of this Machine on the Target (default: %(default)s)",
    )
    backup.set_defaults(run=_backup)

    verify = commands.add_parser(
        "verify",
        help="check that an Archive is intact",
        description="Unpack an Archive to a temporary directory, compare every file "
        "with the manifest, and rebuild and check the git history. Nothing is kept.",
        epilog="Exit codes: 0, the Archive is intact; 1, it is intact, but a problem "
        "when it was saved leaves it incomplete; 2, it is damaged or can't be checked.",
    )
    _add_archive_arguments(verify)
    verify.set_defaults(run=_verify)

    restore = commands.add_parser(
        "restore",
        help="rebuild a Project from an Archive",
        description="Rebuild the Project in an Archive in an empty directory: its main "
        "checkout, linked worktrees and private files.",
        epilog="Exit codes: 0, everything in the Archive was restored; 1, the Project "
        "was restored, but a problem when it was saved leaves the Archive incomplete, "
        "or something couldn't be put back as it was; 2, nothing was restored.",
    )
    _add_archive_arguments(restore)
    restore.add_argument(
        "directory",
        type=Path,
        help="an empty directory, or a new one, for the Project's directories",
    )
    restore.set_defaults(run=_restore)

    message = replacement_message(argv, commands.choices)
    if message is not None:
        raise _UsageError(message, OLD_USAGE, parser)
    return parser.parse_args(argv)


def _add_json(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--json",
        action="store_true",
        help="print one JSON document, also for an error. Its schema is "
        "schemas/private-sync-output.schema.json",
    )
