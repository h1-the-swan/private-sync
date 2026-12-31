import io
import os
import re
import shutil
import sys
from pathlib import Path

import pytest
from lfs_helpers import Store, turn_filter_on
from project_helpers import (
    Preview,
    git,
    make_repo,
    parse_size,
    random_bytes,
    write,
    write_sparse,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
MB = 1024 * KB
LAYERS = ("unsaved", "history", "small-private", "everything-else", "extras")


def items(result: Preview) -> list[str]:
    """The paths of the large items, in order."""
    lines = result.section("Large content").splitlines()
    return [
        re.split(r": | \(in ", line.strip())[0]
        for line in lines
        if re.match(r"  [^ ].*: [\d.]+ [KMG]B \(", line)
    ]


@pytest.fixture
def check_savings(preview, monkeypatch: pytest.MonkeyPatch):
    """Apply each suggestion on its own, and compare the result with what it says."""

    def check(project: Path, rules: str = "") -> Preview:
        def run(rules: str) -> Preview:
            content = io.BytesIO(os.fsencode(rules))
            monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(content))
            return preview(project, "--rules", "-")

        before = run(rules)
        suggested = before.savings()
        assert suggested
        for line, saved in suggested.items():
            after = run(f"{rules}{line}\n")
            for layer in LAYERS:
                old, new = before.rows[layer], after.rows[layer]
                content, archive = saved.get(layer, (0, 0))
                actual = parse_size(old[2]) - parse_size(new[2])
                assert actual == pytest.approx(content, abs=0.1 * MB), (line, layer)
                actual = parse_size(old[3]) - parse_size(new[3])
                assert actual == pytest.approx(archive, abs=0.1 * MB), (line, layer)
        return before

    return check


# Which files and directories are large.


def test_large_file_and_directory_are_shown_with_their_size(
    tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    write_sparse(project / "model.bin", 130)
    for number in range(3):
        write_sparse(project / "runs" / f"{number}.bin", 40)
    write_sparse(project / "exactly.bin", 100)
    write_sparse(project / "small" / "a.bin", 90)

    result = preview(project)

    assert result.code == 0
    assert items(result) == ["model.bin", "runs/"]
    section = result.section("Large content")
    assert "model.bin: 130.0 MB" in section
    assert "runs/: 120.0 MB" in section
    assert "3 files" in section


def test_nothing_is_said_when_nothing_is_large(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write_sparse(project / "a.bin", 50)

    assert "Large content" not in preview(project).out


def test_deepest_directory_with_most_of_the_size_is_shown(
    tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    # Most of `a` is in `a/b/c`, whose own directories hold less than half each.
    for name in ("one", "two", "three"):
        write_sparse(project / "a" / "b" / "c" / name / "x.bin", 60)
    write_sparse(project / "a" / "b" / "other.bin", 20)
    write_sparse(project / "a" / "more" / "x.bin", 20)

    assert items(preview(project)) == ["a/b/c/"]


def test_other_large_directories_beside_the_deepest_one_are_shown(
    tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    for number in range(8):
        write_sparse(project / "top" / "most" / f"{number}.bin", 50)
    for number in range(3):
        write_sparse(project / "top" / "rest" / f"{number}.bin", 40)

    assert items(preview(project)) == ["top/most/", "top/rest/"]


def test_directory_must_hold_a_tenth_of_its_layer(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write_sparse(project / "huge.bin", 1200)
    for number in range(3):
        write_sparse(project / "data" / f"{number}.bin", 40)
    write_sparse(project / "other" / "file.bin", 110)

    # A large file is shown whatever its share is.
    assert items(preview(project)) == ["huge.bin", "other/file.bin"]


def test_large_files_in_a_large_directory_are_counted_there(
    tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    write_sparse(project / "models" / "a.bin", 110)
    write_sparse(project / "models" / "b.bin", 120)
    write_sparse(project / "models" / "c.bin", 115)

    result = preview(project)

    assert items(result) == ["models/"]
    section = result.section("Large content")
    assert "holds 3 files over 100 MB, the largest models/b.bin" in section


def test_top_sets_how_many_large_items_are_shown(
    tmp_path: Path, preview, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "plain"
    for size in (110, 120, 130, 140):
        write_sparse(project / f"{size}.bin", size)

    result = preview(project, "--top", "2")

    assert items(result) == ["140.bin", "130.bin"]
    assert "and 2 more, 230.0 MB in all" in result.section("Large content")
    assert items(preview(project, "--top", "0")) == []
    assert len(items(preview(project))) == 4
    for number in ("-1", "many"):
        with pytest.raises(SystemExit) as error:
            preview(project, f"--top={number}")
        assert error.value.code == 2
        assert "isn't a whole number" in capsys.readouterr().err


# Suggestions, checked by applying them.


def test_what_each_suggestion_saves(tmp_path: Path, check_savings) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "data/\n", "data/same": 9})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    git(repo, "worktree", "add", "-q", str(tmp_path / "without-data"))
    write_sparse(repo / "data" / "a.bin", 90)
    write(repo / "data" / "b.bin", random_bytes(2 * MB))
    write(repo / "data" / "notes.txt", 512 * KB)
    write_sparse(linked / "data" / "a.bin", 110)
    write(linked / "data" / "b.bin", random_bytes(4 * MB, seed=1))

    result = check_savings(repo)

    saved = result.savings()
    assert list(saved) == ["extras /data/a.bin", "never /data/a.bin"]
    assert "data/a.bin (in 2 Checkouts): 200.0 MB" in result.section("Large content")
    assert saved["extras /data/a.bin"].keys() == {"everything-else"}
    assert saved["extras /data/a.bin"]["everything-else"][0] == 90 * MB
    assert saved["never /data/a.bin"]["extras"][0] == 200 * MB
    assert "also leaves out the copy in the main checkout" in result.out


def test_suggestion_for_a_directory_counts_every_layer(
    tmp_path: Path, check_savings
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "data/\n", "data/same": 9})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    for checkout, size in ((repo, 40), (linked, 50)):
        for name in ("a", "b", "c"):
            write_sparse(checkout / "data" / name, size)
        for number in range(4):
            write(checkout / "data" / f"{number}.txt", 768 * KB)

    saved = check_savings(repo).savings()

    assert saved["extras /data/"].keys() == {"small-private", "everything-else"}
    assert saved["extras /data/"]["small-private"][0] == 6 * MB
    assert saved["extras /data/"]["everything-else"][0] == 126 * MB
    assert saved["never /data/"]["extras"][0] == 276 * MB


def test_never_is_not_suggested_for_unsaved_content(
    tmp_path: Path, check_savings
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.bin\n", "a": 1})
    write_sparse(repo / "untracked.dat", 110)
    # One unsaved file among ignored ones is enough.
    for number in range(3):
        write_sparse(repo / "mixed" / f"{number}.bin", 50)
    write(repo / "mixed" / "notes.txt", 10)

    result = check_savings(repo)

    assert items(result) == ["mixed/", "untracked.dat"]
    assert list(result.savings()) == ["extras /mixed/", "extras /untracked.dat"]
    assert "`never` isn't suggested, because it holds unsaved" in result.out


def test_never_is_not_suggested_once_a_rule_has_moved_unsaved_content(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a": 1})
    write_sparse(repo / "untracked.dat", 110)
    write(repo / ".private-sync-rules", "extras *.dat\n")

    result = preview(repo)

    assert items(result) == ["untracked.dat"]
    assert result.savings() == {}


def test_never_is_not_suggested_where_unsaved_work_may_be_unseen(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "vendor/\n"})
    write_sparse(repo / "vendor" / "a.bin", 60)
    write_sparse(repo / "vendor" / "b.bin", 60)
    make_repo(repo / "vendor" / "lib", {"code.py": 10})

    assert list(preview(repo).savings()) == ["extras /vendor/"]


def test_checkouts_that_were_not_looked_at_are_mentioned(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.bin\n"})
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    write_sparse(repo / "large.bin", 110)
    text = "Rules also apply to 1 Checkout not looked at here"

    assert text in preview(repo, "--no-worktrees").out
    assert text not in preview(repo).out


def test_move_that_saves_almost_nothing_is_not_suggested(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "data/\n"})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    write_sparse(linked / "data" / "a.bin", 110)
    write(linked / "data" / "b.txt", 10)
    write(linked / "data" / "a.bin.d", 10)
    for name in ("c", "d"):
        write_sparse(linked / "data" / name, 100)

    assert list(preview(repo).savings()) == ["never /data/"]


def test_never_is_not_suggested_where_git_failed(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a": 1})
    write_sparse(repo / "untracked.dat", 110)
    write(repo / ".git" / "config", "not a config")

    assert list(preview(repo).savings()) == ["extras /untracked.dat"]


@pytest.mark.parametrize(
    "name",
    [
        "with space",
        " around  ",
        "#comment",
        "!important",
        "a*b",
        "what?",
        "[abc]",
        "back\\slash",
        "trailing\\",
        "**",
        "caf\u00e9",
        "'quoted'",
    ],
)
def test_suggested_patterns_match_only_the_item(
    name: str, tmp_path: Path, check_savings
) -> None:
    project = tmp_path / "plain"
    # Names that the pattern would also match if it weren't escaped or tied to the top.
    for other in ("a", "axb", "whatx", "backslash", "trailing", "with", "abc", "x"):
        write(project / other / "f", random_bytes(200 * KB))
        write(project / f"{other}.bin", random_bytes(200 * KB))
    write_sparse(project / name, 120)
    for part in "12345":
        write_sparse(project / "sub" / name / part, 30)
    write_sparse(project / "deeper" / "sub" / name / "f", 5)

    saved = check_savings(project).savings()

    assert len(saved) == 4
    for line, by_cut_off in saved.items():
        size = 150 if "/sub/" in line else 120
        assert {content for content, _ in by_cut_off.values()} == {size * MB}


@pytest.mark.parametrize("name", ["line\nbreak", "tab\t", "latin-\udce9", "\x1b[31m"])
def test_no_rule_is_suggested_for_a_name_that_cannot_be_printed(
    name: str, tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    write_sparse(project / name, 120)

    result = preview(project)

    assert "120.0 MB" in result.section("Large content")
    assert "No Rule is suggested" in result.section("Large content")
    assert result.savings() == {}


def test_path_that_is_a_file_in_one_checkout_and_a_directory_in_another(
    tmp_path: Path, check_savings
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "data\n"})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    write_sparse(repo / "data", 110)
    write_sparse(linked / "data" / "a.bin", 20)

    saved = check_savings(repo).savings()

    assert saved["never /data"]["extras"][0] == 130 * MB


def test_suggestions_add_to_existing_rules(tmp_path: Path, check_savings) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "data/\nnode_modules/\n"})
    for name in ("a", "b", "c"):
        write_sparse(repo / "data" / name, 60)
        write_sparse(repo / "node_modules" / "pkg" / name, 60)

    result = check_savings(
        repo, "small-private /data/a\neverything-else /node_modules/pkg/\n"
    )

    assert result.savings()["extras /data/"]["small-private"][0] == 60 * MB
    assert len(result.savings()) == 4


# Moving a directory also moves what is Ignored in it.


def test_ignored_files_that_a_move_brings_back_are_counted(
    tmp_path: Path, check_savings
) -> None:
    repo = make_repo(
        tmp_path / "repo", {".gitignore": "data/\n", "data/dist/tracked": 9}
    )
    for name in ("a", "b", "c", "d"):
        write_sparse(repo / "data" / name, 100)
    write(repo / "data" / "x.pyc", random_bytes(MB))
    write(repo / "data" / "dist" / "sub" / "out.bin", random_bytes(2 * MB))
    git(repo, "worktree", "add", "-q", str(repo / "data" / "dist" / "worktree"))
    write(repo / "data" / "dist" / "worktree" / "new", random_bytes(MB))

    result = check_savings(repo)

    section = result.section("Large content")
    assert "adds 3.0 MB (~3.0 MB) at extras" in section
    assert "brings back" in section


@pytest.mark.parametrize(
    ("ignored", "rules"),
    [
        ({"data/node_modules/big": 20}, ""),
        ({"data/secret/a": 0}, "never secret/\n"),
        ({f"data/dist/{number}": 0 for number in range(1100)}, ""),
    ],
)
def test_move_that_brings_back_much_ignored_content_is_not_suggested(
    ignored: dict[str, int], rules: str, tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    for name in ("a", "b", "c"):
        write_sparse(project / "data" / name, 100)
    for name, size in ignored.items():
        write_sparse(project / name, size)
    write(project / ".private-sync-rules", rules)

    result = preview(project)

    assert list(result.savings()) == ["never /data/"]
    directory = next(iter(ignored)).rpartition("/")[0]
    assert f"would bring back Ignored content, such as {directory}/" in result.out


def test_move_that_brings_back_a_bare_repository_is_not_suggested(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "data/\n"})
    for name in ("a", "b", "c"):
        write_sparse(repo / "data" / name, 100)
    # Its few small files alone wouldn't be a reason.
    bare = repo / "data" / ".cache" / "clone.git"
    git(repo, "init", "-q", "--bare", "--template=", str(bare))

    result = preview(repo)

    assert list(result.savings()) == ["never /data/"]
    text = "would bring back Ignored content, such as data/.cache/clone.git"
    assert text in result.section("Large content")


def test_suggestions_for_files_of_git_lfs_that_only_the_history_has_otherwise(
    tmp_path: Path, check_savings, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitattributes": "*.dat filter=lfs\n"})
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    store = Store(repo)
    pushed = write_sparse(tmp_path / "pushed", 60).read_bytes()
    unpushed = write_sparse(tmp_path / "unpushed", 70).read_bytes()
    store.commit("data/pushed.dat", pushed)
    git(repo, "push", "-q", "-u", "origin", "main")
    store.commit("data/unpushed.dat", unpushed)
    store.check_out("data/pushed.dat", pushed)
    store.check_out("data/unpushed.dat", unpushed)
    git(repo, "config", "filter.unused.clean", "false")
    turn_filter_on(repo)

    savings = check_savings(repo).savings()

    # Without the file, the history has to have what is on no remote.
    assert savings["never /data/"]["everything-else"][0] == 60 * MB

    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    text = preview(repo).section("Large content")
    assert "No Rule is suggested, because the history would have to have" in text
