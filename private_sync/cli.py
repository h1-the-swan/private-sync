from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from private_sync.explain import ExplainError, explain_path
from private_sync.old_usage import replacement_message
from private_sync.plan import plan_project
from private_sync.preview import preview_plan
from private_sync.project import ProjectError
from private_sync.report import render_explanation, render_preview
from private_sync.rules import RulesError, read_rules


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


def _count(text: str) -> int:
    if not text.isdecimal():
        raise argparse.ArgumentTypeError(f"{text!r} isn't a whole number from 0 up")
    return int(text)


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


def main(argv: list[str] | None = None) -> int:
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

    message = replacement_message(argv, commands.choices)
    if message is not None:
        parser.error(message)

    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    return args.run(args)
