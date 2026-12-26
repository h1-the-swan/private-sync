from __future__ import annotations

import argparse
import logging
import sys

from private_sync.old_usage import replacement_message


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


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        prog="private-sync",
        description="Save a whole Project as dated, encrypted Archives.",
        epilog="This version is still being built and has no commands yet.",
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

    message = replacement_message(argv, commands.choices)
    if message is not None:
        parser.error(message)

    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    return args.run(args)
