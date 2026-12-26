import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from project_helpers import git, make_repo, tree_state, write

from private_sync.cli import main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024


class Explanation:
    """What `private-sync explain` printed and returned."""

    def __init__(self, code: int, out: str) -> None:
        self.code = code
        self.out = out
        fields = (line.split(": ", 1) for line in out.splitlines() if ": " in line)
        self.fields = {field[0]: field[1] for field in fields}

    @property
    def layer(self) -> str:
        return self.fields["Layer"]

    @property
    def reason(self) -> str:
        return self.fields["Reason"]

    @property
    def cut_offs(self) -> str:
        return self.fields["Cut-offs that include it"]

    def row(self, layer: str) -> list[str]:
        """The files, size and reason in the only table row for a Layer."""
        (row,) = (line for line in self.out.splitlines() if line.startswith(layer))
        return row.split(maxsplit=4)[1:]


@pytest.fixture
def explain(capsys: pytest.CaptureFixture[str]) -> Callable[..., Explanation]:
    def run(path: Path, *options: str) -> Explanation:
        code = main(["explain", str(path), *options])
        captured = capsys.readouterr()
        assert captured.err == ""
        return Explanation(code, captured.out)

    return run


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = make_repo(
        tmp_path / "repo",
        {".gitignore": "*.env\n*.bin\nnode_modules/\ndata/\n", "same.txt": 10},
    )
    write(repo / "new.txt", 30)
    write(repo / "secret.env", 40)
    write(repo / "large.bin", b"\0" * 20 * KB)
    write(repo / "node_modules" / "pkg" / "index.js", 50)
    write(repo / "data" / "a.csv", 60)
    write(repo / "data" / "a.log", 60)
    write(repo / "data" / "keep" / "b.csv", 70)
    return repo


def test_files_without_a_rule(repo: Path, explain) -> None:
    unsaved = explain(repo / "new.txt")
    clean = explain(repo / "same.txt")
    small = explain(repo / "secret.env")
    large = explain(repo / "large.bin")

    assert unsaved.code == 0
    assert (unsaved.layer, unsaved.reason) == ("unsaved", "untracked")
    assert unsaved.cut_offs == (
        "unsaved, history, small-private, everything-else, extras"
    )
    assert (clean.layer, clean.reason) == ("history", "tracked and unchanged")
    assert (small.layer, small.reason) == ("small-private", "gitignored, under 16 KB")
    assert small.cut_offs == "small-private, everything-else, extras"
    assert (large.layer, large.reason) == ("everything-else", "gitignored, not small")
    assert large.fields["Size"] == "20.0 KB"
    assert large.fields["Path"] == "large.bin"
    assert str(repo) in large.fields["Project"]


def test_file_and_directory_with_a_built_in_ignore(repo: Path, explain) -> None:
    for path in ("node_modules", "node_modules/pkg", "node_modules/pkg/index.js"):
        ignored = explain(repo / path)

        assert ignored.code == 0
        assert ignored.layer == "none, because it is Ignored"
        assert ignored.reason == "built-in ignore: node_modules"
        assert ignored.cut_offs == "none"


def test_rule_is_named_with_its_line(repo: Path, explain) -> None:
    write(
        repo / ".private-sync-rules",
        "# comment\nnever data/\nextras data/keep/\nnever *.log\nunsaved *.pem\n",
    )

    left_out = explain(repo / "data" / "a.csv")
    log = explain(repo / "data" / "a.log")
    kept = explain(repo / "data" / "keep" / "b.csv")

    assert left_out.layer == "none, because it is Ignored"
    assert left_out.reason == "line 2 of .private-sync-rules: never data/"
    assert log.reason == "line 4 of .private-sync-rules: never *.log"
    assert kept.layer == "extras"
    assert kept.reason == "line 3 of .private-sync-rules: extras data/keep/"
    assert kept.cut_offs == "extras"
    assert kept.fields["Git state"] == "gitignored"


def test_rule_that_cannot_change_a_clean_tracked_file(repo: Path, explain) -> None:
    write(repo / ".private-sync-rules", "never same.txt\n")

    result = explain(repo / "same.txt")

    assert (result.layer, result.reason) == ("history", "tracked and unchanged")
    assert "line 1 of .private-sync-rules: never same.txt" in result.fields["Note"]


def test_directory_shows_the_layers_of_its_files(repo: Path, explain) -> None:
    write(repo / "mixed" / "a.txt", 10)
    write(repo / "mixed" / "sub" / "b.txt", 20)
    write(repo / "mixed" / "c.env", 5)
    write(repo / "mixed" / "d.bin", 5)
    write(repo / "mixed" / "node_modules" / "e.js", 5)
    write(repo / "elsewhere.txt", 10)
    write(repo / ".private-sync-rules", "extras *.bin\n")

    result = explain(repo / "mixed")

    assert result.code == 0
    assert result.fields["Path"] == "mixed/"
    assert result.row("unsaved") == ["2", "30", "B", "untracked"]
    assert result.row("small-private") == ["1", "5", "B", "gitignored, under 16 KB"]
    assert result.row("extras") == [
        *("1", "5", "B"),
        "line 1 of .private-sync-rules: extras *.bin",
    ]
    assert "mixed/node_modules/" in result.out


def test_ignored_directory_shows_what_rules_bring_back(repo: Path, explain) -> None:
    write(repo / ".private-sync-rules", "never data/\nextras data/keep/\n")

    result = explain(repo / "data")

    assert result.layer == "none, because it is Ignored"
    assert result.row("extras")[:3] == ["1", "70", "B"]


def test_whole_project(repo: Path, explain) -> None:
    result = explain(repo)

    assert result.code == 0
    assert result.fields["Path"] == "./"
    assert result.row("history")[0] == "2"


def test_explain_agrees_with_preview(repo: Path, explain, preview) -> None:
    write(repo / ".private-sync-rules", "never data/\nextras data/keep/\nnever *.env\n")
    counted = {
        name: int(row[0])
        for name, row in preview(repo).rows.items()
        if name not in ("Layer", "history")
    }

    explained = dict.fromkeys(counted, 0)
    for dirpath, _dirnames, filenames in os.walk(repo):
        if ".git" in Path(dirpath).parts:
            continue
        for name in filenames:
            layer = explain(Path(dirpath) / name).layer
            if layer in explained:
                explained[layer] += 1

    assert explained == counted


# Paths with nothing to assign.


def test_empty_directory(repo: Path, explain) -> None:
    (repo / "empty" / "sub").mkdir(parents=True)

    result = explain(repo / "empty")

    assert result.code == 0
    assert result.layer == "none, because it holds no files that can be saved"


def test_pipe(repo: Path, explain) -> None:
    os.mkfifo(repo / "queue")

    result = explain(repo / "queue")

    assert result.code == 0
    assert result.layer == "none, because it is a socket, pipe or device"


@pytest.mark.parametrize("path", [".git", ".git/config"])
def test_git_directory_is_part_of_history(path: str, repo: Path, explain) -> None:
    result = explain(repo / path)

    assert result.code == 0
    assert result.layer == "history"


# Finding the Project.


def test_symlink_is_explained_and_not_its_target(repo: Path, explain) -> None:
    (repo / "link.env").symlink_to("large.bin")

    result = explain(repo / "link.env")

    assert result.fields["Path"] == "link.env"
    assert result.layer == "small-private"


def test_path_through_a_symlink_is_explained_where_it_is(repo: Path, explain) -> None:
    (repo / "short").symlink_to("data/keep")

    assert explain(repo / "short" / "b.csv").fields["Path"] == "data/keep/b.csv"


def test_relative_path(repo: Path, explain, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(repo / "data" / "keep")

    assert explain(Path("b.csv")).fields["Path"] == "data/keep/b.csv"
    assert explain(Path("../a.csv")).fields["Path"] == "data/a.csv"
    assert explain(Path(".")).fields["Path"] == "data/keep/"
    assert explain(Path("..")).fields["Path"] == "data/"


def test_plain_directory_is_found_by_its_rules_or_named(
    tmp_path: Path, explain
) -> None:
    project = tmp_path / "plain"
    write(project / "sub" / "a.txt", 10)

    named = explain(project / "sub" / "a.txt", "--project", str(project))
    write(project / ".private-sync-rules", "extras sub/\n")
    found = explain(project / "sub" / "a.txt")

    assert (named.layer, named.reason) == ("small-private", "no git state, under 16 KB")
    assert found.layer == "extras"


def test_named_project_is_used_instead_of_a_nested_repository(
    repo: Path, explain
) -> None:
    nested = make_repo(repo / "vendor", {"code.py": 10})

    alone = explain(nested / "code.py")
    in_outer = explain(nested / "code.py", "--project", str(repo))

    assert alone.layer == "history"
    assert in_outer.layer == "unsaved"
    assert in_outer.fields["Path"] == "vendor/code.py"
    assert in_outer.code == 1
    assert "nested repository" in in_outer.out


def test_path_in_a_linked_worktree(repo: Path, explain) -> None:
    beside = repo.parent / "beside"
    nested = repo / "node_modules" / "nested"
    for number, checkout in enumerate((beside, nested)):
        git(repo, "worktree", "add", "-q", "-b", f"b{number}", str(checkout))
        write(checkout / "data" / "a.csv", 10)
        write(checkout / "large.bin", b"\0" * 20 * KB)
    write(repo / ".private-sync-rules", "never data/\n")
    write(beside / ".private-sync-rules", "extras data/\n")

    for checkout in (beside, nested):
        ruled = explain(checkout / "data" / "a.csv")
        large = explain(checkout / "large.bin", "--project", str(repo))

        assert ruled.fields["Project"] == f"{repo} (git repository)"
        assert ruled.fields["Checkout"] == f"worktree {checkout.name}, {checkout}"
        assert ruled.fields["Path"] == "data/a.csv"
        assert ruled.reason == "line 1 of .private-sync-rules: never data/"
        assert (large.layer, large.cut_offs) == ("extras", "extras")
    assert explain(repo / "new.txt").fields["Checkout"] == "main checkout"


def test_path_beside_a_bare_repository_is_in_no_checkout(
    tmp_path: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(tmp_path / "all" / ".git"))
    notes = write(tmp_path / "all" / "notes.txt", 10)

    assert main(["explain", str(notes)]) == 2
    assert "isn't in a Checkout" in capsys.readouterr().err


# Errors.


@pytest.mark.parametrize(
    ("path", "options", "expected"),
    [
        ("repo/missing.txt", [], "No such file"),
        ("repo/same.txt/below", [], "Not a directory"),
        ("outside.txt", [], "--project"),
        ("outside.txt", ["--project", "repo"], "isn't in"),
        ("repo/same.txt", ["--project", "missing"], "can't read"),
        ("repo/.git/config", ["--project", "."], "nested repository"),
    ],
)
def test_path_that_cannot_be_explained(
    path: str,
    options: list[str],
    expected: str,
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(repo.parent)
    write(repo.parent / "outside.txt", 1)

    assert main(["explain", path, *options]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert expected in captured.err


def test_mistake_in_the_rules_is_an_error(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo / ".private-sync-rules", "history src/\n")

    assert main(["explain", str(repo / "new.txt")]) == 2
    assert "line 1: " in capsys.readouterr().err


# Problems and side effects.


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_only_problems_with_the_path_count(repo: Path, explain) -> None:
    (repo / "secret.env").chmod(0)

    unreadable = explain(repo / "secret.env")

    assert unreadable.code == 1
    assert unreadable.layer == "small-private"
    assert "can't be read" in unreadable.out
    assert explain(repo / "new.txt").code == 0


def test_git_failure_is_a_problem(repo: Path, explain) -> None:
    write(repo / ".git" / "config", "not a config")

    result = explain(repo / "new.txt")

    assert result.code == 1
    assert result.layer == "small-private"
    assert "git failed" in result.out


def test_unusual_file_names_are_printed_safely(repo: Path, explain) -> None:
    path = write(repo / os.fsdecode(b"\x1b[31m\xe9\n"), 10)

    result = explain(path)

    assert result.layer == "unsaved"
    assert "\x1b" not in result.out
    assert r"\351" in result.fields["Path"]


def test_source_is_unchanged(repo: Path, explain) -> None:
    write(repo / ".private-sync-rules", "small-private *.js\n")
    os.utime(repo / "same.txt", (1, 1))
    git(repo, "config", "core.untrackedCache", "true")
    before = tree_state(repo)

    explain(repo / "node_modules")

    assert tree_state(repo) == before
