from __future__ import annotations

import argparse
import logging
import shlex
from pathlib import Path

from private_sync.defaults import (
    DEFAULT_IGNORE_FILENAME,
    render_default_ignore_template,
)
from private_sync.planner import (
    DEFAULT_MAX_TOTAL_MB,
    METADATA_DIR_NAME,
    build_sync_plan,
    discover_repos,
    oversized_report_text,
    write_summary,
    write_summary_json,
)
from private_sync.repo_folder import check_machine, default_machine, repo_folder
from private_sync.syncer import build_rsync_command, run_sync

logger = logging.getLogger(__name__)


def _non_negative_mb(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not number >= 0:
        raise argparse.ArgumentTypeError(f"must be zero or more: {value!r}")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="private-sync",
        description="Sync repositories while excluding large files.",
    )
    parser.add_argument(
        "source",
        type=Path,
        nargs="?",
        help="Repository path or parent directory",
    )
    parser.add_argument("target", type=Path, nargs="?", help="Target root directory")
    parser.add_argument(
        "--multi-repo",
        action="store_true",
        help="Treat source as a parent directory that contains multiple repositories.",
    )
    parser.add_argument(
        "--machine",
        default=None,
        help=(
            "Machine name for the top folder level on the Target "
            "(default: the short hostname)."
        ),
    )
    parser.add_argument(
        "--max-total-mb",
        type=_non_negative_mb,
        default=DEFAULT_MAX_TOTAL_MB,
        help=(
            "Maximum total size to include per repository "
            f"(default: {DEFAULT_MAX_TOTAL_MB}MB)"
        ),
    )
    parser.add_argument(
        "--max-file-mb",
        type=_non_negative_mb,
        default=None,
        help=(
            "Hard Limit on file size; larger files are never synced. Without it, a "
            "Soft Limit is derived from --max-total-mb."
        ),
    )
    parser.add_argument(
        "--no-size-exclusions",
        action="store_true",
        help=(
            "All-or-Nothing Mode: no Oversized or Trimmed files. A Repo whose "
            "total after ignore rules exceeds --max-total-mb is reported and "
            "skipped, the run continues, and the exit code is non-zero (1, or "
            "rsync's code if an rsync run failed)."
        ),
    )
    parser.add_argument(
        "--print-rsync-command",
        action="store_true",
        help="Print rsync commands without executing.",
    )
    parser.add_argument(
        "--human-readable",
        action="store_true",
        help=(
            "Also pass --human-readable to rsync for its own stats output. "
            "Summary output always includes human-readable size fields."
        ),
    )
    parser.add_argument(
        "--summary-json",
        action="store_true",
        help="Also write summary.json to the Repo Folder's .private-sync/ for tooling.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase logging verbosity (-v, -vv, -vvv).",
    )
    parser.add_argument(
        "--init-ignore",
        action="store_true",
        help=(
            "Create a starter .private-sync-ignore in the source repo "
            "or current directory."
        ),
    )
    return parser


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


def _resolve_repos(source: Path, multi_repo: bool) -> list[Path]:
    if multi_repo:
        repos = discover_repos(source)
    else:
        repos = [source]

    if not repos:
        mode = "multi-repo" if multi_repo else "single-repo"
        raise ValueError(f"No repositories found for {mode} mode at: {source}")

    return repos


def _init_ignore_file(source: Path) -> Path:
    ignore_path = source / DEFAULT_IGNORE_FILENAME
    if ignore_path.exists():
        raise FileExistsError(f"Ignore file already exists: {ignore_path}")

    ignore_path.write_text(render_default_ignore_template(), encoding="utf-8")
    logger.info(f"Created starter ignore file at {ignore_path}")
    print(ignore_path)
    return ignore_path


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)

    if args.init_ignore:
        source = (args.source or Path.cwd()).resolve()
        if not source.exists() or not source.is_dir():
            parser.error(f"Source path does not exist or is not a directory: {source}")
        if args.target is not None:
            parser.error("Target is not used with --init-ignore")
        try:
            _init_ignore_file(source)
        except FileExistsError as exc:
            parser.error(str(exc))
        return 0

    if args.source is None or args.target is None:
        parser.error("source and target are required unless --init-ignore is used")

    source = args.source.resolve()
    target = args.target.resolve()

    if not source.exists() or not source.is_dir():
        parser.error(f"Source path does not exist or is not a directory: {source}")

    try:
        repos = _resolve_repos(source, args.multi_repo)
    except ValueError as exc:
        parser.error(str(exc))

    logger.info(f"Resolved {len(repos)} repository/repositories")

    try:
        machine = check_machine(args.machine or default_machine())
        repo_folders = {repo: repo_folder(target, repo, machine) for repo in repos}
    except ValueError as exc:
        parser.error(str(exc))

    if args.no_size_exclusions and args.max_file_mb is not None:
        logger.warning("--max-file-mb is ignored in All-or-Nothing Mode")

    code = 0
    skipped: list[Path] = []
    for repo in repos:
        logger.info(f"Planning sync for {repo}")
        plan = build_sync_plan(
            repo_path=repo,
            max_total_mb=args.max_total_mb,
            max_file_mb=args.max_file_mb,
            bypass_size_exclusions=args.no_size_exclusions,
        )
        if args.no_size_exclusions and plan.over_budget:
            print(oversized_report_text(plan))
            logger.error(
                f"{repo}: over its Size Budget in All-or-Nothing Mode; skipped, "
                "nothing synced"
            )
            skipped.append(repo)
            continue
        folder = repo_folders[repo]
        sync_command = build_rsync_command(
            plan,
            folder,
            human_readable=args.human_readable,
            print_only=args.print_rsync_command,
        )
        if args.print_rsync_command:
            print(
                f"# excludes written to temporary file {sync_command.excludes_file}; "
                "nothing written to the Target"
            )
            # rsync creates only the last level of the destination.
            print(f"mkdir -p {shlex.quote(str(folder))}")
        else:
            write_summary(plan, machine, folder)
            if args.summary_json:
                write_summary_json(plan, machine, folder)
            else:
                # rsync protects .private-sync/, so an earlier run's JSON would linger.
                (folder / METADATA_DIR_NAME / "summary.json").unlink(missing_ok=True)
        rc = run_sync(sync_command, print_only=args.print_rsync_command)
        if rc != 0:
            code = rc
        logger.info(f"Finished sync for {repo}\n")

    if skipped:
        logger.error(
            f"Skipped {len(skipped)} Repo(s) over the Size Budget: "
            + ", ".join(str(repo) for repo in skipped)
        )
        if code == 0:
            code = 1
    return code
