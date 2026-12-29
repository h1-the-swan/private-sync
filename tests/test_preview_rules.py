import os
import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, preview_error, tree_state, write

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
EMPTY = ("0", "0 B")


def write_rules(project: Path, *rules: str) -> None:
    """Write the Rules file and leave it out itself, so it isn't in any count."""
    lines = ["never /.private-sync-rules", *rules]
    write(project / ".private-sync-rules", "\n".join(lines) + "\n")


def test_rules_move_and_leave_out_files(tmp_path: Path, preview) -> None:
    repo = make_repo(
        tmp_path / "repo", {".gitignore": "*.bin\n*.env\n", "edited.txt": 5}
    )
    write(repo / "edited.txt", 20)
    write(repo / "new.txt", 30)
    write(repo / "scratch" / "notes.txt", 40)
    write(repo / "a.env", 50)
    write(repo / "keys.bin", b"\0" * 20 * KB)
    write_rules(
        repo,
        "never edited.txt",
        "extras scratch/",
        "everything-else *.env",
        "small-private /keys.bin",
    )

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == ("1", "30 B")
    assert result.layer("small-private") == ("1", "20.0 KB")
    assert result.layer("everything-else") == ("1", "50 B")
    assert result.layer("extras") == ("1", "40 B")
    ignored = result.section("Ignored")
    assert "edited.txt" in ignored
    assert "line 2: never edited.txt (1)" in result.out


def test_rule_cannot_take_a_clean_tracked_file_out_of_history(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"data/same.txt": 10, "data/sub/same.txt": 10})
    write(repo / "data" / "sub" / "new.txt", 10)
    write_rules(repo, "never data/")

    result = preview(repo)

    assert result.layer("unsaved") == EMPTY
    assert "2 tracked and unchanged files" in result.out
    assert "data/ (apart from files" in result.section("Ignored")


def test_what_the_history_has_is_not_listed_as_ignored(
    tmp_path: Path, preview, backups: Backups
) -> None:
    files = {"src/a.py": 1, "src/lib/b.py": 1, "mixed/c.py": 1}
    repo = make_repo(tmp_path / "repo", files)
    write(repo / "mixed" / "new.py", 1)
    write_rules(repo, "never src/", "never mixed/")

    ignored = preview(repo).section("Ignored")
    document = backups.run(repo).unpack(tmp_path / "unpacked").not_included

    assert "src/" not in ignored
    assert "mixed/ (apart from files that the history has)" in ignored
    listed = document.partition("## Ignored")[2]
    assert "main/src/" not in listed
    assert "main/mixed/  (apart from files that the history has" in listed

    # An edited file is in no Layer.
    write(repo / "src" / "lib" / "b.py", 2)
    assert "src/ (apart from" in preview(repo).section("Ignored")


def test_rules_apply_to_a_plain_directory(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / "a.txt", 10)
    write(project / "tmp" / "b.txt", 20)
    write_rules(project, "extras a.txt", "never tmp/")

    result = preview(project)

    assert result.layer("small-private") == EMPTY
    assert result.layer("extras") == ("1", "10 B")


def test_everything_can_be_left_out_except_some_paths(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"same.txt": 10})
    write(repo / "a.txt", 10)
    write(repo / "docs" / "b.txt", 20)
    write_rules(repo, "never *", "unsaved docs/")

    result = preview(repo)

    assert result.layer("unsaved") == ("1", "20 B")
    assert "1 tracked and unchanged file" in result.out
    assert result.section("Ignored").split() == [".private-sync-rules", "a.txt"]


# Bringing back what is Ignored.


@pytest.mark.parametrize(
    "rule",
    [
        "small-private /node_modules/pkg/certs/key.pem",
        "small-private node_modules/**/key.pem",
        "small-private certs/",
        "small-private *.pem",
    ],
)
def test_rule_brings_back_a_path_in_an_ignored_directory(
    rule: str, tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "node_modules/\n"})
    write(repo / "node_modules" / "pkg" / "certs" / "key.pem", 10)
    write(repo / "node_modules" / "pkg" / "index.js", 1000)
    # A repository in an Ignored directory stays Ignored.
    make_repo(repo / "node_modules" / "cloned", {"code.js": 1000})
    write_rules(repo, rule)

    result = preview(repo)

    assert result.code == 0
    assert result.layer("small-private") == ("1", "10 B")
    assert result.layer("unsaved") == EMPTY
    ignored = result.section("Ignored")
    assert ignored.split() == [".private-sync-rules", "node_modules/"]


def test_rule_brings_back_a_whole_ignored_directory(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / "dist" / "a.txt", 10)
    write(project / "dist" / "sub" / "b.pyc", 10)
    write(project / "dist" / "node_modules" / "c.js", 10)
    write(project / "sub" / "dist" / "d.txt", 10)
    write_rules(project, "everything-else /dist/")

    result = preview(project)

    assert result.layer("everything-else") == ("3", "30 B")
    assert "sub/dist/" in result.section("Ignored")


def test_later_rule_wins_below_a_directory_left_out(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "data/\n"})
    write(repo / "data" / "raw" / "a.csv", 10)
    write(repo / "data" / "keep" / "b.csv", 20)
    write(repo / "data" / "keep" / "c.log", 40)
    write_rules(repo, "never data/", "extras data/keep/", "never *.log")

    result = preview(repo)

    assert result.layer("extras") == ("1", "20 B")
    assert result.layer("small-private") == EMPTY
    assert "data/keep/c.log" in result.section("Ignored")
    assert "raw" not in result.out


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
@pytest.mark.parametrize(
    "rules",
    [
        ["small-private /certs/*.pem"],
        ["small-private node_modules/other/*.pem"],
        ["never *.pem"],
        ["small-private *.pem", "never node_modules/"],
    ],
)
def test_ignored_directory_is_not_searched_if_no_rule_can_match_there(
    rules: list[str], tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "node_modules/\n"})
    closed = write(repo / "node_modules" / "pkg" / "a.pem", 10).parent
    closed.chmod(0)
    write_rules(repo, *rules)
    try:
        result = preview(repo)
    finally:
        closed.chmod(0o755)

    assert result.code == 0
    assert "node_modules/" in result.section("Ignored")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_directory_that_may_hold_a_match_is_a_problem(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "node_modules/\n"})
    closed = write(repo / "node_modules" / "pkg" / "a.pem", 10).parent
    closed.chmod(0)
    write_rules(repo, "small-private *.pem")
    try:
        result = preview(repo)
    finally:
        closed.chmod(0o755)

    assert result.code == 1
    assert "node_modules/pkg/" in result.section("Problems")


# What is left out on purpose isn't a problem.


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_leaving_out_unreadable_paths_solves_the_problem(
    tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    write(project / "open.txt", 10)
    write(project / "closed.txt", 10).chmod(0)
    closed = write(project / "closed" / "a.txt", 10).parent
    closed.chmod(0)
    write_rules(project, "never closed.txt", "never closed/")
    try:
        result = preview(project)
    finally:
        closed.chmod(0o755)

    assert result.code == 0
    assert "closed/" in result.section("Ignored")


def test_leaving_out_a_nested_repository_and_a_pipe(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 1})
    make_repo(repo / "vendor" / "lib", {"code.py": 10})
    os.mkfifo(repo / "queue")
    write_rules(repo, "never vendor/", "never queue")

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == EMPTY
    assert result.section("Notes") == ""
    assert "queue" in result.section("Ignored")


# One file for every Checkout.


def test_rules_of_the_main_checkout_apply_to_every_checkout(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "data/\nbuild/\n"})
    beside = tmp_path / "beside"
    nested = repo / "build" / "nested"
    git(repo, "worktree", "add", "-q", str(beside))
    git(repo, "worktree", "add", "-q", str(nested))
    for checkout in (repo, beside, nested):
        write(checkout / "data" / "raw.csv", 10)
        write(checkout / "build" / "out.pem", 10)
        write(checkout / "new.txt", 10)
    write_rules(repo, "never /data/", "extras *.pem", "small-private /new.txt")
    # Only the main checkout's file is read. Its first Rule leaves this one out.
    write(beside / ".private-sync-rules", "never *\n")

    result = preview(repo)

    assert result.code == 0
    assert result.layer("unsaved") == EMPTY
    assert result.layer("small-private") == ("3", "30 B")
    assert result.layer("extras") == ("3", "30 B")
    assert "data/ (in 3 Checkouts)" in result.section("Ignored")
    assert preview(beside).out == result.out
    assert preview(nested).out == result.out


@pytest.mark.parametrize("name", ["project.git", "project/.bare", "project/.git"])
def test_rules_of_a_bare_repository_are_in_its_directory(
    name: str, tmp_path: Path, preview
) -> None:
    source = make_repo(tmp_path / "source", {"a.txt": 10})
    bare = tmp_path / name
    git(tmp_path, "clone", "-q", "--bare", str(source), str(bare))
    if bare.name == ".bare":
        write(bare.parent / ".git", "gitdir: ./.bare\n")
    first = tmp_path / "first"
    git(bare, "worktree", "add", "-q", str(first))
    write(first / "new.txt", 10)
    # A Project kept in `.git` or `.bare` is identified by the directory that holds it.
    root = bare if bare.name == "project.git" else bare.parent
    write(root / ".private-sync-rules", "extras new.txt\n")

    result = preview(first)

    assert f"Project: {root} (bare git repository)" in result.out
    assert result.layer("extras") == ("1", "10 B")
    assert result.layer("unsaved") == EMPTY


def test_old_ignore_file_counts_only_where_rules_are_read(
    tmp_path: Path, preview, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    write(linked / ".private-sync-ignore", "a.txt\n")
    in_linked = preview(linked)
    write(repo / ".private-sync-ignore", "a.txt\n")

    assert in_linked.code == 0
    assert str(repo / ".private-sync-ignore") in preview_error(capsys, linked)


# The Rules file itself.


def test_rules_file_is_backed_up_like_any_other_file(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 1})
    write(repo / ".private-sync-rules", "# nothing\n")

    assert preview(repo).layer("unsaved") == ("1", "10 B")


def test_mistakes_in_the_rules_stop_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 1})
    write(repo / ".private-sync-rules", "never a\nhistory b\nsecrets c\n")

    error = preview_error(capsys, repo)

    assert ".private-sync-rules" in error
    assert "line 2: " in error
    assert "line 3: " in error


@pytest.mark.parametrize("kind", ["directory", "broken link"])
def test_rules_that_cannot_be_read_stop_the_run(
    kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "plain"
    project.mkdir()
    if kind == "directory":
        (project / ".private-sync-rules").mkdir()
    else:
        (project / ".private-sync-rules").symlink_to("nowhere")

    assert "can't read" in preview_error(capsys, project)


def test_file_names_that_are_not_utf_8_can_be_matched(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / os.fsdecode(b"latin-\xe9"), 10)
    content = b"never /.private-sync-rules\r\nextras latin-\xe9\r\n"
    write(project / ".private-sync-rules", b"\xef\xbb\xbf" + content)

    assert preview(project).layer("extras") == ("1", "10 B")


def test_source_is_unchanged(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "node_modules/\n"})
    write(repo / "node_modules" / "a.pem", 10)
    write_rules(repo, "small-private *.pem")
    git(repo, "add", ".private-sync-rules")
    before = tree_state(repo)

    preview(repo)

    assert tree_state(repo) == before


# The ignore file of older versions.


def suggested_rules(error: str) -> list[str]:
    return [line.strip() for line in error.splitlines() if line.startswith("    ")]


def test_old_ignore_file_stops_the_run_and_is_converted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 1})
    write(
        repo / ".private-sync-ignore",
        "# comment\ndir:tmp-*\nfile:*.local.json\ncache/\nscratch\n\ndocs/*.pdf\n"
        "dir:node_modules\nfile:*.pyc\n.git\n.vscode/\n",
    )

    error = preview_error(capsys, repo)

    assert suggested_rules(error) == [
        "never tmp-*/",
        "never *.local.json",
        "never cache/",
        "never scratch",
        "never /docs/**/*.pdf",
        "never .vscode/",
    ]
    assert str(repo / ".private-sync-ignore") in error
    assert ".private-sync-rules" in error
    assert "built-in ignores still apply" in error


def test_old_ignore_file_with_only_defaults_needs_no_rules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "plain"
    write(project / ".private-sync-ignore", "dir:build\nfile:.DS_Store\n*.swp\n")

    error = preview_error(capsys, project)

    assert suggested_rules(error) == []
    assert "Delete it" in error


def test_old_ignore_file_keeps_a_pattern_that_is_built_in_only_beside_a_build_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "plain"
    write(project / ".private-sync-ignore", "dir:target\ndir:build\n")

    assert suggested_rules(preview_error(capsys, project)) == ["never target/"]


# Each old pattern, with files and whether the old version left them out. It compared a
# pattern with a file's name and with its whole path, and `*` also matched "/".
OLD_PATTERNS = {
    "file:*.log": {"a.log": True, "x/b.log": True, "a.txt": False},
    "dir:out*": {"output/a": True, "x/out/a": True, "x/outer": False},
    "data/raw": {"data/raw/a": True, "x/data/raw/a": False, "data/b": False},
    "data/*.csv": {"data/a.csv": True, "data/x/b.csv": True, "x/data/c.csv": False},
    "a/*/b": {"a/x/b": True, "a/x/y/b": True, "a/b": False},
    "dir:*/gen": {"x/gen/a": True, "x/y/gen/a": True, "gen/a": False},
    "[!a]bc": {"xbc": True, "abc": False},
    "[^a]bc": {"^bc": True, "abc": True, "xbc": False},
    "x\\y": {"x\\y": True, "xy": False},
    "file:!important": {"!important": True, "important": False},
    "file:#draft": {"#draft": True, "draft": False},
    "un[closed": {"un[closed": True, "unc": False},
    "a[]b]c": {"a]c": True, "abc": True, "axc": False},
    "with space": {"with space": True, "with": False},
}


@pytest.mark.parametrize("line", OLD_PATTERNS)
def test_converted_rules_leave_out_the_same_files(
    line: str, tmp_path: Path, preview, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "plain"
    old = write(project / ".private-sync-ignore", f"{line}\n")
    rules = suggested_rules(preview_error(capsys, project))
    old.unlink()
    for path in OLD_PATTERNS[line]:
        write(project / path, 1)
    write_rules(project, *rules)

    kept = [path for path, left_out in OLD_PATTERNS[line].items() if not left_out]

    assert len(rules) == 1
    assert preview(project).layer("small-private")[0] == str(len(kept))


def test_old_patterns_without_an_equivalent_are_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "plain"
    # The first never matched anything, and the second can't be printed as text.
    write(project / ".private-sync-ignore", b"/anchored\nlatin-\xe9\ndir:\nok\n")

    error = preview_error(capsys, project)

    assert suggested_rules(error) == ["never ok"]
    assert "line 1: /anchored" in error
    assert r"latin-\351" in error
