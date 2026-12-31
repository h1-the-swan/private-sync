import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from json_helpers import JsonRun, run_json
from project_helpers import git, make_repo, tree_state, write

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
LAYERS = ["unsaved", "history", "small-private", "everything-else", "extras"]


@pytest.fixture
def explain(capsys: pytest.CaptureFixture[str]) -> Callable[..., JsonRun]:
    def run(path: Path, *options: str | Path) -> JsonRun:
        return run_json(capsys, "explain", path, "--json", *options)

    return run


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = make_repo(
        tmp_path / "repo",
        {".gitignore": "*.env\n!keep.env\n/data/\n", "same": 1, "data/same": 1},
    )
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    write(repo / "a.env", 40)
    write(repo / "keep.env", 1)
    write(repo / "data" / "a.csv", 60)
    write(repo / "data" / "big.csv", b"\0" * 20 * KB)
    write(repo / "dist" / "out.js", 70)
    write(tmp_path / "linked" / "data" / "b.csv", 60)
    return repo


def test_gitignored_file(repo: Path, explain) -> None:
    os.utime(repo / "a.env", (1_600_000_000, 1_600_000_000))
    before = tree_state(repo)

    result = explain(repo / "a.env")

    assert tree_state(repo) == before
    assert result.code == 0
    data = result.explanation
    assert data["project"] == {"path": str(repo), "kind": "repository"}
    assert (data["checkout"], data["checkout_path"]) == ("main", str(repo))
    assert (data["path"], data["path_type"]) == ("a.env", "file")
    assert data["pattern"] == "/a.env"
    assert (data["layer"], data["ignored"]) == ("small-private", False)
    assert "gitignored" in data["reason"]
    assert data["rule"] is None
    assert data["included_by"] == LAYERS[2:]
    gitignore = {"source": ".gitignore", "line": 1, "pattern": "*.env"}
    assert data["gitignore_rule"] == gitignore
    assert (data["content"]["files"], data["content"]["size"]) == (1, 40)
    assert data["content"]["newest_modification_time"] == "2020-09-13T12:26:40Z"
    assert data["content"]["assignments"][0]["git_state"] == "gitignored"


def test_file_that_git_does_not_ignore(repo: Path, explain) -> None:
    brought_back = explain(repo / "keep.env").explanation
    tracked = explain(repo / "data" / "same").explanation

    assert brought_back["layer"] == "unsaved"
    assert brought_back["gitignore_rule"] is None
    assert tracked["layer"] == "history"
    assert tracked["gitignore_rule"] is None


def test_rules_and_built_in_ignores(repo: Path, explain) -> None:
    write(repo / ".private-sync-rules", "never same\nextras *.env\nnever /data/\n")
    write(repo / ".git" / "info" / "exclude", "dist\n")

    moved = explain(repo / "a.env").explanation
    tracked = explain(repo / "same").explanation
    left_out = explain(repo / "data" / "a.csv").explanation
    built_in = explain(repo / "dist").explanation

    rule = {"source": "project", "line": 2, "destination": "extras", "pattern": "*.env"}
    assert (moved["layer"], moved["rule"]) == ("extras", rule)
    assert tracked["layer"] == "history"
    assert tracked["rule"] is None
    assert tracked["rule_without_effect"]["line"] == 1
    assert moved["rule_without_effect"] is None
    assert (left_out["layer"], left_out["ignored"]) == (None, True)
    assert left_out["rule"]["destination"] == "never"
    assert left_out["included_by"] == []
    assert left_out["content"]["files"] == 0
    assert left_out["content"]["newest_modification_time"] is None
    assert (built_in["path"], built_in["path_type"]) == ("dist/", "directory")
    assert built_in["ignored"]
    assert built_in["rule"] == {
        "source": "built-in",
        "line": None,
        "destination": "never",
        "pattern": "dist",
    }


def test_directory_in_a_linked_worktree(repo: Path, explain) -> None:
    linked = repo.parent / "linked"
    for number in range(25):
        write(linked / "data" / f"{number:02}" / "node_modules" / "x.js", 1)

    data = explain(linked / "data").explanation

    assert data["checkout"] == "worktrees/linked"
    assert data["checkout_path"] == str(linked)
    assert data["pattern"] == "/data/"
    assert (data["layer"], data["reason"], data["ignored"]) == (None, None, False)
    assert data["gitignore_rule"]["pattern"] == "/data/"
    assert [
        (group["layer"], group["git_state"], group["files"], group["size"])
        for group in data["content"]["assignments"]
    ] == [("history", "clean", 1, 1), ("small-private", "gitignored", 1, 60)]
    ignored = data["ignored_paths"]
    assert len(ignored["items"]) == 20
    assert ignored["omitted"] == {"count": 5, "size": None}
    assert ignored["items"][0]["path"] == "data/00/node_modules/"
    assert ignored["items"][0]["rule"]["pattern"] == "node_modules"


def test_checkout_and_git_data(repo: Path, explain) -> None:
    whole = explain(repo).explanation
    git_data = explain(repo / ".git" / "HEAD").explanation

    assert (whole["path"], whole["pattern"]) == ("./", None)
    assert whole["content"]["files"] == 8
    assert git_data["layer"] == "history"
    assert git_data["pattern"] is None


def test_problems_and_notes(repo: Path, explain) -> None:
    os.mkfifo(repo / "pipe")
    write(repo / "nested" / ".git", "gitdir: nowhere")

    pipe = explain(repo / "pipe")
    nested = explain(repo / "nested", "--project", repo)

    assert (pipe.code, pipe.explanation["path_type"]) == (0, "special-file")
    assert pipe.explanation["layer"] is None
    assert not pipe.explanation["ignored"]
    assert nested.code == 1
    (problem,) = nested.explanation["problems"]["items"]
    assert (problem["code"], problem["path"]) == ("git-failed", "nested")


def test_plain_directory_and_name_that_is_not_utf8(tmp_path: Path, explain) -> None:
    path = write(tmp_path / "plain" / "caf\udce9.txt", 3)

    result = explain(path, "--project", path.parent)

    data = result.explanation
    assert data["path"] == r'"caf\351.txt"'
    assert data["pattern"] is None
    assert data["gitignore_rule"] is None
    assert data["content"]["assignments"][0]["git_state"] == "no-git"
    assert explain(path, "--project", path.parent).out == result.out
