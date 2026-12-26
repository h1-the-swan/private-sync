"""`backup --max-size`, which counts content before it is compressed."""

import os
import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, random_bytes, write

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

KB = 1024


@pytest.fixture
def notes(home: Path) -> Path:
    """A plain directory with 2 KB in `small-private` and 40 KB after it."""
    write(home / "notes" / "a.txt", 2 * KB)
    write(home / "notes" / "large.bin", b"\0" * 40 * KB)
    return home / "notes"


def on_target(backups: Backups) -> list[Path]:
    return list(backups.target.rglob("*"))


def test_content_over_the_maximum_writes_nothing(notes: Path, backups: Backups) -> None:
    error = backups.fail(notes, "--max-size", "41.9KB")

    assert "42.0 KB (43,008 bytes)" in error
    assert "--max-size" in error
    assert on_target(backups) == []


@pytest.mark.parametrize("size", ["42KB", "42 kb", "43008B", "0.5 MB", "1GB", "1TB"])
def test_content_up_to_the_maximum_is_saved(
    size: str, notes: Path, backups: Backups
) -> None:
    # The content compresses to much less, which makes no difference.
    assert backups.run(notes, "--max-size", size).code == 0


def test_maximum_applies_to_the_cut_off(notes: Path, backups: Backups) -> None:
    options = ("--through", "small-private", "--max-size")

    assert backups.run(notes, *options, "2KB").code == 0
    assert "2.0 KB (2,048 bytes)" in backups.fail(notes, *options, "2047B")


@pytest.mark.parametrize("size", ["50", "", "KB", "-1KB", "1,5GB", "5 PB", "1e3 KB"])
def test_unclear_size_is_a_usage_error(
    size: str, notes: Path, backups: Backups, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        backups.run(notes, f"--max-size={size}")

    assert exc_info.value.code == 2
    assert "500MB" in capsys.readouterr().err
    assert on_target(backups) == []


def test_history_counts_with_the_size_of_the_git_directory(
    home: Path, tmp_path: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.bin": random_bytes(100 * KB)})

    error = backups.fail(repo, "--max-size", "100KB")
    assert "history" in error
    assert on_target(backups) == []

    unpacked = backups.run(repo, "--max-size", "110KB").unpack(tmp_path / "unpacked")
    in_archive = (unpacked.root / "git").rglob("*")
    size = sum(path.stat().st_size for path in in_archive if path.is_file())
    assert backups.run(repo, "--max-size", f"{size}B").code == 0
    assert f"({size:,} bytes)" in backups.fail(repo, "--max-size", f"{size - 1}B")
    # Without the history, the changed files are all there is.
    assert backups.run(repo, "--through", "unsaved", "--max-size", "0B").code == 0


def test_estimate_of_the_history_does_not_decide(home: Path, backups: Backups) -> None:
    # As loose objects, versions of a file take much more space than in a bundle.
    repo = make_repo(home / "repo", {})
    content = os.urandom(50 * KB)
    for number in range(10):
        write(repo / "a.bin", content + bytes([number]))
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", str(number))

    assert backups.run(repo, "--max-size", "100KB").code == 0


def test_files_over_the_maximum_stop_the_run_before_the_bundle(
    home: Path, backups: Backups
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    write(repo / "new.bin", 3 * KB)
    # git can't bundle a history that lacks an object.
    commit = git(repo, "rev-parse", "HEAD:a.txt").strip()
    (repo / ".git" / "objects" / commit[:2] / commit[2:]).unlink()

    assert "--max-size" in backups.fail(repo, "--max-size", "2KB")
