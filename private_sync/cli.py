from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from contextlib import suppress
from pathlib import Path
from typing import TextIO

from private_sync.backup import BackupError, create_backup
from private_sync.config import ConfigError
from private_sync.encryption import EncryptionError, create_key_file, without_keys
from private_sync.explain import ExplainError, explain_path
from private_sync.layers import LAYERS
from private_sync.old_usage import replacement_message
from private_sync.paths import display_path
from private_sync.plan import plan_project
from private_sync.preview import preview_plan
from private_sync.project import ProjectError
from private_sync.repo_folder import default_machine
from private_sync.report import (
    parse_size,
    render_backup,
    render_explanation,
    render_key_pair,
    render_preview,
)
from private_sync.rules import RulesError, read_rules
from private_sync.stop_signals import Stopped, stop_signals


def _open_standard_streams() -> None:
    """Let files that are opened later not take the numbers of closed streams.

    Otherwise an Archive could be what a child process has as its stdout or stderr.
    """
    descriptor = os.open(os.devnull, os.O_RDWR)
    while descriptor <= 2:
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


def _preview(args: argparse.Namespace) -> int:
    try:
        rules = read_rules(args.rules) if args.rules is not None else None
        plan = plan_project(args.project, rules=rules, include_worktrees=args.worktrees)
    except (ProjectError, RulesError) as exc:
        print(f"private-sync: error: {exc}", file=sys.stderr)
        return 2
    _print(render_preview(preview_plan(plan, top=args.top)))
    return 1 if plan.has_problems else 0


def _explain(args: argparse.Namespace) -> int:
    try:
        explanation = explain_path(args.path, args.project)
    except (ExplainError, ProjectError, RulesError) as exc:
        print(f"private-sync: error: {exc}", file=sys.stderr)
        return 2
    _print(render_explanation(explanation))
    return 1 if explanation.problems else 0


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
            )
    except (
        BackupError,
        ConfigError,
        EncryptionError,
        ProjectError,
        RulesError,
        Stopped,
    ) as exc:
        _report(f"error: nothing was saved: {without_keys(str(exc))}")
        return 2
    except Exception as exc:
        # Python would exit with 1, which stands for an Archive with a problem.
        details = without_keys(traceback.format_exc())
        reason = without_keys(f"{type(exc).__name__}: {exc}")
        _report(f"{details}private-sync: error: nothing was saved: {reason}")
        return 2
    if not _try_to_print(render_backup(backup)):
        place = display_path(str(backup.path))
        problems = " There were problems." if backup.has_problems else ""
        _report(
            f"can't print the summary, but the Archive was saved: {place}{problems}"
        )
    return 1 if backup.has_problems else 0


def main(argv: list[str] | None = None) -> int:
    _open_standard_streams()
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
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
    # code, with `set_defaults`.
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
    preview.set_defaults(run=_preview)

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
    explain.set_defaults(run=_explain)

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

    message = replacement_message(argv, commands.choices)
    if message is not None:
        parser.error(message)

    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    return args.run(args)
