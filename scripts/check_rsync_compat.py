#!/usr/bin/env python3
"""Check that private-sync works with this machine's rsync.

macOS ships rsync 2.6.9 or openrsync, which the test suite can't cover on Linux. This
script builds throwaway Repos and Targets in a temporary directory, runs private-sync on
them with /usr/bin/rsync, and reports whether each check passed. Nothing outside the
temporary directory is written. It needs Python 3.10 or later and zsh, and private-sync
doesn't have to be installed:

    python3 scripts/check_rsync_compat.py
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MACHINE = "check"
METADATA_DIR = ".private-sync"
MB = 1024 * 1024


class Checker:
    def __init__(self, work: Path, rsync: Path) -> None:
        self.home = work / "home"
        self.targets = work / "targets"
        temp = work / "tmp"
        for directory in (self.home, self.targets, temp):
            directory.mkdir()
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "TMPDIR": str(temp),
            "PATH": f"{rsync.parent}{os.pathsep}{os.environ.get('PATH', '')}",
            "PYTHONPATH": str(PROJECT_ROOT),
        }
        self.failures = 0

    def section(self, title: str) -> None:
        print(f"\n{title}")

    def check(self, description: str, passed: bool, detail: str = "") -> None:
        print(f"  {'PASS' if passed else 'FAIL'}  {description}")
        if not passed:
            self.failures += 1
            if detail:
                print("        " + detail.strip().replace("\n", "\n        "))

    def make_repo(self, name: str, files: dict[str, int]) -> Path:
        repo = self.home / "code" / name
        for relative, size in files.items():
            path = repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * size)
        return repo

    def folder(self, repo: Path, target: str) -> Path:
        return self.targets / target / MACHINE / repo.relative_to(self.home)

    def run(self, repo: Path, target: str, *options: str) -> str:
        """Run private-sync, check that it succeeded, and return its stdout."""
        command = [sys.executable, "-m", "private_sync", str(repo)]
        command += [str(self.targets / target), "--machine", MACHINE, *options]
        result = subprocess.run(
            command, env=self.env, capture_output=True, text=True, check=False
        )
        self.check(
            f"private-sync {' '.join(options) or '(default options)'} exits with 0",
            result.returncode == 0,
            f"exit code {result.returncode}\n{result.stdout}{result.stderr}",
        )
        return result.stdout

    def present(self, folder: Path, *names: str) -> None:
        for name in names:
            self.check(f"{name} should be on the Target", (folder / name).exists())

    def absent(self, folder: Path, *names: str) -> None:
        for name in names:
            self.check(
                f"{name} should not be on the Target", not (folder / name).exists()
            )

    def summary_kept(self, folder: Path) -> None:
        self.present(
            folder,
            f"{METADATA_DIR}/summary.txt",
            f"{METADATA_DIR}/rsync-excludes.txt",
        )


def synced_files(folder: Path) -> dict[str, bytes]:
    """Every file under a Repo Folder except private-sync's own metadata."""
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file() and path.relative_to(folder).parts[0] != METADATA_DIR
    }


def check_escaping(checker: Checker) -> None:
    checker.section("1. Special characters in excluded file names")
    large = ["a*b.txt", "c\\d.txt", "e*\\f.txt", "g?h.txt", "i[j].txt"]
    # Each of these is excluded too if a special character isn't taken literally.
    small = ["aXb.txt", "cd.txt", "e*Xf.txt", "e*f.txt", "gXh.txt", "ij.txt"]
    sizes = {name: 2 * MB for name in large} | {name: 10 for name in small}
    repo = checker.make_repo("escaping", sizes)
    checker.run(repo, "escaping", "--max-file-mb", "1")
    folder = checker.folder(repo, "escaping")
    checker.absent(folder, *large)
    checker.present(folder, *small)
    checker.summary_kept(folder)


def check_deletion(checker: Checker) -> None:
    checker.section("2 and 3. Newly excluded files are deleted; the Summary is kept")
    files = {"large.bin": 3 * MB, "note.log": 10, "logs/a.txt": 10, "keep.txt": 10}
    repo = checker.make_repo("deletion", files | {"removed.txt": 10})
    folder = checker.folder(repo, "deletion")

    checker.run(repo, "deletion", "--max-file-mb", "10")
    checker.present(folder, *files, "removed.txt")
    checker.summary_kept(folder)

    print("  -- large.bin becomes Trimmed; removed.txt is deleted from the Repo")
    (repo / "removed.txt").unlink()
    checker.run(repo, "deletion", "--max-file-mb", "10", "--max-total-mb", "2")
    checker.absent(folder, "large.bin", "removed.txt")
    checker.present(folder, "note.log", "logs/a.txt", "keep.txt")
    checker.summary_kept(folder)

    print("  -- note.log and logs/ become Ignored")
    (repo / ".private-sync-ignore").write_text("file:note.log\ndir:logs\n")
    checker.run(repo, "deletion", "--max-file-mb", "10", "--max-total-mb", "2")
    checker.absent(folder, "large.bin", "note.log", "logs")
    checker.present(folder, "keep.txt")
    checker.summary_kept(folder)


def check_anchoring(checker: Checker) -> None:
    checker.section("4. Excluding a root file leaves its namesakes alone")
    repo = checker.make_repo("anchoring", {"big.bin": 2 * MB, "sub/big.bin": 10})
    checker.run(repo, "anchoring", "--max-file-mb", "1")
    folder = checker.folder(repo, "anchoring")
    checker.absent(folder, "big.bin")
    checker.present(folder, "sub/big.bin")
    checker.summary_kept(folder)


def check_printed_commands(checker: Checker) -> None:
    checker.section("5. Printed commands run in zsh")
    repo = checker.make_repo(
        "it's $HOME & more",
        {"a*b.txt": 2 * MB, "aXb.txt": 10, "sub/c d.txt": 10},
    )
    options = ("--max-file-mb", "1")
    printed = checker.run(repo, "printed", *options, "--print-rsync-command")
    checker.check(
        "printing the commands doesn't create the Target",
        not (checker.targets / "printed").exists(),
    )
    zsh = shutil.which("zsh")
    if zsh is None:
        checker.check("zsh is installed", False)
        return
    result = subprocess.run(
        [zsh, "-f"],
        input=printed,
        env=checker.env,
        capture_output=True,
        text=True,
        check=False,
    )
    checker.check(
        "zsh runs them without errors",
        result.returncode == 0 and not result.stderr,
        f"exit code {result.returncode}\n{result.stderr}",
    )
    checker.run(repo, "direct", *options)
    from_printed = synced_files(checker.folder(repo, "printed"))
    checker.check(
        "they copy the same files as a normal run",
        bool(from_printed)
        and from_printed == synced_files(checker.folder(repo, "direct")),
        f"copied: {sorted(from_printed)}",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--rsync",
        type=Path,
        default=Path("/usr/bin/rsync"),
        help="rsync binary to check; it must be named rsync (default: %(default)s)",
    )
    parser.add_argument(
        "--keep", action="store_true", help="Keep the temporary directory."
    )
    args = parser.parse_args()
    # macOS's own python3 can be older than this.
    if sys.version_info < (3, 10):  # noqa: UP036
        parser.error("Python 3.10 or later is required")
    rsync = args.rsync.absolute()
    if rsync.name != "rsync" or not os.access(rsync, os.X_OK):
        parser.error(f"not an executable named rsync: {rsync}")

    version = subprocess.run(
        [str(rsync), "--version"], capture_output=True, text=True, check=False
    )
    print(f"System: {platform.platform()}")
    print(f"rsync:  {rsync}")
    for line in (version.stdout + version.stderr).strip().splitlines()[:2]:
        print(f"        {line}")
    if platform.system() != "Darwin":
        print("Note: this isn't macOS, so it says nothing about macOS's rsync.")

    work = Path(tempfile.mkdtemp(prefix="private-sync-check-")).resolve()
    checker = Checker(work, rsync)
    finished = False
    try:
        check_escaping(checker)
        check_deletion(checker)
        check_anchoring(checker)
        check_printed_commands(checker)
        finished = True
    finally:
        if args.keep or checker.failures or not finished:
            print(f"\nFiles kept in {work}")
        else:
            shutil.rmtree(work)

    if checker.failures:
        print(f"\nFAILED: {checker.failures} check(s) failed")
        return 1
    print("\nAll checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
