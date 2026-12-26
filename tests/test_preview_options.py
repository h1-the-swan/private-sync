import io
import shutil
import sys
from pathlib import Path

import pytest
from project_helpers import git, make_repo, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def give_input(monkeypatch: pytest.MonkeyPatch, content: str | bytes) -> None:
    content = content.encode() if isinstance(content, str) else content
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(content)))


def error_of(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    assert main(["preview", *argv]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


# Trying Rules without writing them to the Project.


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.env\ndata/\n", "same": 1})
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    for checkout in (repo, tmp_path / "linked"):
        write(checkout / "a.env", 10)
        write(checkout / "data" / "raw.csv", 20)
        write(checkout / "new.txt", 40)
    return repo


def test_rules_from_a_file_or_stdin_work_like_the_same_file_in_the_project(
    repo: Path, tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = b"never data/\r\nextras *.env\nnever no-such-file\nnever latin-\xe9"
    # Only this file's size counts, so that the content is the same in all three runs.
    write(repo / ".private-sync-rules", b"#" * len(rules))
    elsewhere = write(tmp_path / "other-rules", rules)
    before = tree_state(repo)

    from_file = preview(repo, "--rules", str(elsewhere))
    give_input(monkeypatch, rules)
    from_stdin = preview(tmp_path / "linked", "--rules", "-")

    assert tree_state(repo) == before
    write(repo / ".private-sync-rules", rules)
    in_project = preview(repo)
    assert in_project.layer("extras") == ("2", "20 B")
    assert from_file.out == in_project.out
    assert from_stdin.out == in_project.out


def test_tried_rules_replace_those_of_the_project(
    repo: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(repo / ".private-sync-rules", "never *\nnot a rule\n")
    give_input(monkeypatch, "")

    assert preview(repo, "--rules", "-").layer("small-private") == ("4", "60 B")


def test_mistakes_in_tried_rules_name_where_they_came_from(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = write(tmp_path / "other-rules", "secrets a\n")
    give_input(monkeypatch, "never a\nsecrets a\n")

    from_file = error_of(capsys, str(repo), "--rules", str(other))
    from_stdin = error_of(capsys, str(repo), "--rules", "-")

    assert f"{other}:\n  line 1: " in from_file
    assert "standard input:\n  line 2: " in from_stdin
    missing = error_of(capsys, str(repo), "--rules", str(tmp_path / "missing"))
    assert "missing: No such file" in missing
    assert "can't read" in error_of(capsys, str(repo), "--rules", str(tmp_path))


# The ignore file of older versions, next to a Rules file.


def test_old_ignore_file_next_to_rules_is_only_a_note(
    repo: Path, preview, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo / ".private-sync-ignore", "*.env\n")
    write(repo / ".private-sync-rules", "never data/\n")

    result = preview(repo)

    assert result.code == 0
    note = result.section("Notes")
    assert ".private-sync-ignore isn't used" in note
    assert ".private-sync-rules" in note
    assert result.layer("small-private") == ("2", "20 B")
    assert main(["explain", str(repo / "a.env")]) == 0
    assert ".private-sync-ignore isn't used" in capsys.readouterr().out


def test_mistake_in_the_rules_still_stops_next_to_an_old_ignore_file(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo / ".private-sync-ignore", "*.env\n")
    write(repo / ".private-sync-rules", "secrets a\n")

    assert "line 1: " in error_of(capsys, str(repo))


def test_tried_rules_bypass_an_old_ignore_file(
    repo: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(repo / ".private-sync-ignore", "*.env\n")
    give_input(monkeypatch, "never data/\n")

    result = preview(repo, "--rules", "-")

    assert result.code == 0
    assert result.section("Notes") == ""
    assert result.layer("small-private") == ("2", "20 B")
