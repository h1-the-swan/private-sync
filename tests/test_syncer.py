import shutil
import subprocess
from pathlib import Path

import pytest

from private_sync.planner import Exclusion, SyncPlan, Thresholds, build_sync_plan
from private_sync.syncer import build_rsync_command, run_sync

# build_rsync_command looks rsync up on PATH, so every test here needs it.
pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync not installed"
)


def test_build_rsync_command_writes_excludes_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    (repo / ".git").mkdir(parents=True)

    plan = SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(
            max_total_bytes=1000,
            max_file_bytes=500,
        ),
        total_scanned_bytes=0,
        included_bytes=0,
        exclusions=[],
    )

    command = build_rsync_command(plan, target / "repo")

    assert (
        command.excludes_file
        == target / "repo" / ".private-sync" / "rsync-excludes.txt"
    )
    assert command.excludes_file.exists()
    assert not (repo / ".private-sync").exists()

    content = command.excludes_file.read_text(encoding="utf-8")
    assert content == "/.git\n/.private-sync\n"
    assert "--protect-args" not in command.command
    assert "--delete-excluded" in command.command
    assert "--filter=P /.private-sync/" in command.command


def test_print_only_writes_excludes_to_a_temporary_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    target = tmp_path / "target"

    command = build_rsync_command(_plan(repo, []), target / "repo", print_only=True)

    try:
        assert not target.exists()
        assert not command.excludes_file.is_relative_to(tmp_path)
        assert command.excludes_file.read_text(encoding="utf-8") == (
            "/.git\n/.private-sync\n"
        )
    finally:
        command.excludes_file.unlink()


def _plan(repo: Path, exclusions: list[Exclusion]) -> SyncPlan:
    return SyncPlan(
        repo_path=repo,
        thresholds=Thresholds(
            max_total_bytes=1000,
            max_file_bytes=500,
        ),
        total_scanned_bytes=0,
        included_bytes=0,
        exclusions=exclusions,
    )


def _excludes_lines(tmp_path: Path, exclusions: list[Exclusion]) -> list[str]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    command = build_rsync_command(_plan(repo, exclusions), tmp_path / "target")
    return command.excludes_file.read_text(encoding="utf-8").splitlines()


def test_excludes_are_anchored_at_repo_root(tmp_path: Path) -> None:
    lines = _excludes_lines(
        tmp_path,
        [
            Exclusion(
                path="notes.txt",
                category="trimmed",
                path_type="file",
                size_bytes=1,
                reason="r",
            ),
            Exclusion(
                path="data/big.csv",
                category="trimmed",
                path_type="file",
                size_bytes=1,
                reason="r",
            ),
        ],
    )

    assert lines == ["/.git", "/.private-sync", "/notes.txt", "/data/big.csv"]


def test_directory_excludes_get_trailing_slash(tmp_path: Path) -> None:
    lines = _excludes_lines(
        tmp_path,
        [
            Exclusion(
                path="build",
                category="oversized",
                path_type="directory",
                size_bytes=1,
                reason="r",
            ),
            Exclusion(
                path="sub/node_modules",
                category="ignored",
                path_type="directory",
                size_bytes=None,
                reason="r",
            ),
            Exclusion(
                path="sub/.git",
                category="ignored",
                path_type="directory",
                size_bytes=None,
                reason="r",
            ),
        ],
    )

    assert lines == [
        "/.git",
        "/.private-sync",
        "/build/",
        "/sub/node_modules/",
        "/sub/.git/",
    ]


def test_wildcard_characters_are_escaped(tmp_path: Path) -> None:
    lines = _excludes_lines(
        tmp_path,
        [
            Exclusion(
                path="a[1].txt",
                category="trimmed",
                path_type="file",
                size_bytes=1,
                reason="r",
            ),
            Exclusion(
                path="what?",
                category="trimmed",
                path_type="file",
                size_bytes=1,
                reason="r",
            ),
            Exclusion(
                path="x*y\\z",
                category="trimmed",
                path_type="file",
                size_bytes=1,
                reason="r",
            ),
        ],
    )

    assert lines == [
        "/.git",
        "/.private-sync",
        "/a\\[1].txt",
        "/what\\?",
        "/x\\*y\\\\z",
    ]


def test_backslash_without_wildcard_is_left_literal(tmp_path: Path) -> None:
    # rsync only treats "\" as an escape when the pattern contains a wildcard.
    lines = _excludes_lines(
        tmp_path,
        [
            Exclusion(
                path="a\\b.txt",
                category="trimmed",
                path_type="file",
                size_bytes=1,
                reason="r",
            )
        ],
    )

    assert lines == ["/.git", "/.private-sync", "/a\\b.txt"]


def test_top_level_git_is_written_once(tmp_path: Path) -> None:
    lines = _excludes_lines(
        tmp_path,
        [
            Exclusion(
                path=".git",
                category="ignored",
                path_type="directory",
                size_bytes=None,
                reason="r",
            )
        ],
    )

    assert lines == ["/.git", "/.private-sync"]


def test_rsync_applies_only_the_listed_exclusions(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    for rel in [
        "notes.txt",
        "sub/notes.txt",
        "a[1].txt",
        "a1.txt",
        "sub/a[1].txt",
        "x*y",
        "xzy",
        "back\\slash",
        "data/big.csv",
        "x/data/big.csv",
    ]:
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rel, encoding="utf-8")
    (repo / ".git").mkdir()
    (repo / ".git" / "HEAD").write_text("ref", encoding="utf-8")

    plan = _plan(
        repo,
        [
            Exclusion(
                path=rel, category="trimmed", path_type="file", size_bytes=1, reason="r"
            )
            for rel in ["notes.txt", "a[1].txt", "x*y", "back\\slash", "data/big.csv"]
        ],
    )
    command = build_rsync_command(plan, target / "repo")
    assert run_sync(command) == 0

    synced = {
        path.relative_to(target / "repo").as_posix()
        for path in (target / "repo").rglob("*")
        if path.is_file()
    }
    assert synced == {
        "sub/notes.txt",
        "a1.txt",
        "sub/a[1].txt",
        "xzy",
        "x/data/big.csv",
        ".private-sync/rsync-excludes.txt",
    }


def test_rsync_honours_planned_directory_and_git_exclusions(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    target = tmp_path / "target"
    outside = tmp_path / "outside"
    (outside / "pkg").mkdir(parents=True)
    (outside / "pkg" / "index.js").write_text("x", encoding="utf-8")
    for rel in ["keep.txt", "build/out.o", "sub/keep.txt", "other/build"]:
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rel, encoding="utf-8")
    # Worktree and submodule gitlinks are .git files, not directories.
    (repo / ".git").write_text("gitdir: /elsewhere/.git\n", encoding="utf-8")
    (repo / "sub" / ".git").write_text("gitdir: /elsewhere/sub\n", encoding="utf-8")
    (repo / "node_modules").symlink_to(outside, target_is_directory=True)

    plan = build_sync_plan(repo, max_total_mb=10)
    command = build_rsync_command(plan, target / "repo")
    assert run_sync(command) == 0

    synced = {
        path.relative_to(target / "repo").as_posix()
        for path in (target / "repo").rglob("*")
        if path.is_file() or path.is_symlink()
    }
    assert synced == {
        "keep.txt",
        "sub/keep.txt",
        "other/build",
        ".private-sync/rsync-excludes.txt",
    }


def test_printed_command_is_shell_safe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "it's $x"
    repo.mkdir()
    command = build_rsync_command(
        _plan(repo, []), tmp_path / "target" / "a b", print_only=True
    )
    try:
        assert run_sync(command, print_only=True) == 0
        printed = capsys.readouterr().out.strip()
        # Let a real shell parse it, so variable expansion is caught too.
        echoed = subprocess.run(
            ["sh", "-c", f"printf '%s\\n' {printed}"],
            capture_output=True,
            text=True,
            check=True,
            env={"x": "EXPANDED"},
        ).stdout
        assert echoed.splitlines() == command.command
    finally:
        command.excludes_file.unlink()
