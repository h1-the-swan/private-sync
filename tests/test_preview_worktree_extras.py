"""What `preview` says about linked worktrees that have something in `extras`."""

import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from json_helpers import run_json
from lfs_helpers import Store, turn_filter_on
from project_helpers import (
    git,
    give_input,
    make_repo,
    random_bytes,
    write,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
TITLE = "Linked worktrees with content in extras"
LINE = "everything-else /results/"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    ignore = "/results/\n/cache/\n/top.bin\n*.tmp\n"
    return make_repo(tmp_path / "repo", {".gitignore": ignore, "a": 1})


@pytest.fixture
def linked(repo: Path) -> Path:
    return add_worktree(repo, "linked")


def add_worktree(repo: Path, name: str) -> Path:
    git(repo, "worktree", "add", "-q", str(repo.parent / name))
    return repo.parent / name


@pytest.fixture
def preview_json(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., dict]:
    def run(project: Path, *options: str, rules: str = "") -> dict:
        give_input(monkeypatch, rules)
        argv = ("preview", project, "--json", "--rules", "-", *options)
        return run_json(capsys, *argv).preview

    return run


@pytest.fixture
def check_suggestion(preview_json):
    """Apply the only suggestion, and compare the result with what it says.

    Returns what the line saves at `everything-else` and at `extras`.
    """

    def check(project: Path, rules: str = "") -> tuple[int, int]:
        def run(rules: str) -> tuple[list[dict], dict]:
            found = preview_json(project, rules=rules)
            return found["cut_offs"], found

        before, found = run(rules)
        (item,) = found["worktrees_with_extras"]["items"]
        assert item["withheld"] == []
        (suggestion,) = item["suggestions"]
        assert suggestion["code"] == "move-to-everything-else"
        assert not suggestion["needs_confirmation"]
        after, _ = run(f"{rules}{suggestion['line']}\n")
        actual = [
            {
                "cut_off": old["cut_off"],
                "size": old["size"] - new["size"],
                "estimated_archive_size": old["estimated_archive_size"]
                - new["estimated_archive_size"],
            }
            for old, new in zip(before, after, strict=True)
        ]
        assert suggestion["savings"] == actual
        # A file in a later Layer would take something out of a smaller backup.
        assert [saving["size"] for saving in actual[:3]] == [0, 0, 0]
        return actual[3]["size"], actual[4]["size"]

    return check


def reason(preview: dict) -> tuple[str, str]:
    """Why the only worktree listed has no suggestion."""
    (item,) = preview["worktrees_with_extras"]["items"]
    assert item["suggestions"] == []
    (withheld,) = item["withheld"]
    assert withheld["code"] == "move-to-everything-else"
    return withheld["reason_code"], withheld["message"]


# The list.


def test_worktrees_are_listed_with_their_largest_directory(
    repo: Path, linked: Path, preview
) -> None:
    other = add_worktree(repo, "other")
    add_worktree(repo, "nothing")
    write(repo / "results" / "of-main.bin", b"\0" * 900 * KB)
    write(linked / "results" / "deep" / "a.bin", b"\0" * 60 * KB)
    write(linked / "results" / "deep" / "b.bin", b"\0" * 60 * KB)
    write(linked / "results" / "c.bin", b"\0" * 20 * KB)
    write(linked / "cache" / "d.bin", b"\0" * 20 * KB)
    write(linked / "new.txt", 500 * KB)
    write(other / "cache" / "one.bin", b"\0" * 200 * KB)

    section = re.sub(r" \(~.*?\)", "", preview(repo).section(TITLE))

    assert section.splitlines() == [
        "  other: 200.0 KB in 1 file, of which cache/ has 200.0 KB",
        "    everything-else /cache/",
        "      adds 220.0 KB at everything-else, from 2 Checkouts",
        "  linked: 160.0 KB in 4 files, of which results/deep/ has 120.0 KB",
        "    everything-else /results/deep/",
        "      adds 120.0 KB at everything-else",
    ]


def test_directory_is_looked_for_in_the_largest_one_at_the_top(
    repo: Path, linked: Path, preview_json
) -> None:
    # No part of `results` is as large as `cache`, but together they are.
    for name, size in (("run0", 160), ("run1", 50), ("run2", 50)):
        write(linked / "results" / name / "a.bin", b"\0" * size * KB)
    write(linked / "cache" / "b.bin", b"\0" * 170 * KB)

    def largest() -> dict:
        (item,) = preview_json(repo)["worktrees_with_extras"]["items"]
        return item["largest"]

    assert largest() == {"path": "results/run0/", "files": 1, "size": 160 * KB}
    write(linked / "results" / "run1" / "c.bin", b"\0" * 90 * KB)
    assert largest() == {"path": "results/", "files": 4, "size": 350 * KB}


def test_nothing_is_said_without_such_content(
    repo: Path, linked: Path, preview, preview_json
) -> None:
    write(repo / "results" / "a.bin", b"\0" * 60 * KB)
    write(linked / "new.txt", 60 * KB)

    assert TITLE not in preview(repo).out
    nothing = {"items": [], "omitted": {"count": 0, "size": 0}}
    assert preview_json(repo)["worktrees_with_extras"] == nothing


def test_top_sets_how_many_are_listed(repo: Path, preview, preview_json) -> None:
    for size in (20, 30, 40):
        write(add_worktree(repo, f"w{size}") / "top.bin", b"\0" * size * KB)

    section = preview(repo, "--top", "1").section(TITLE)

    assert "  w40: 40.0 KB in 1 file, of which top.bin has 40.0 KB\n" in section
    assert "w30" not in section
    assert "  and 2 more worktrees, 50.0 KB in all\n" in section
    found = preview_json(repo, "--top", "1")["worktrees_with_extras"]
    assert found["omitted"] == {"count": 2, "size": 50 * KB}
    (item,) = found["items"]
    assert item["checkout"] == "worktrees/w40"
    assert (item["files"], item["size"]) == (1, 40 * KB)
    assert item["largest"] == {"path": "top.bin", "files": 1, "size": 40 * KB}


def test_several_projects_count_them(repo: Path, linked: Path, preview) -> None:
    write(linked / "results" / "a.bin", b"\0" * 200 * KB)

    result = preview(repo.parent, "--multi-project")
    text = "Not shown here: 1 linked worktree with content in extras\n"
    assert text in result.out
    write(add_worktree(repo, "other") / "results" / "a.bin", b"\0" * 200 * KB)
    # Those that a list would cut off count too.
    result = preview(repo.parent, "--multi-project", "--top", "1")
    text = "Not shown here: 2 linked worktrees with content in extras\n"
    assert text in result.out


def test_line_for_the_same_directory_in_several_worktrees_is_shown_once(
    repo: Path, linked: Path, preview
) -> None:
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)
    write(add_worktree(repo, "other") / "results" / "a.bin", b"\0" * 50 * KB)

    section = preview(repo).section(TITLE)

    assert section.count(LINE) == 1
    assert re.search(
        r"adds 110.0 KB .* at everything-else, from 2 Checkouts\n", section
    )
    assert section.endswith("    see above for results/\n")


# Suggestions, checked by applying them.


def test_suggestion_covers_the_directory_in_every_checkout(
    repo: Path, linked: Path, check_suggestion
) -> None:
    write(repo / "results" / "a.bin", random_bytes(70 * KB))
    write(linked / "results" / "a.bin", random_bytes(60 * KB, seed=1))
    write(linked / "results" / "b.bin", b"\0" * 50 * KB)
    write(linked / "cache" / "c.bin", b"\0" * 20 * KB)

    assert check_suggestion(repo) == (-110 * KB, 0)


def test_ignored_files_that_the_line_brings_back_are_counted(
    repo: Path, linked: Path, check_suggestion, preview
) -> None:
    write(linked / "results" / "a.bin", random_bytes(900 * KB))
    write(linked / "results" / "x.pyc", random_bytes(2 * KB))
    write(repo / "results" / "dist" / "y.bin", random_bytes(3 * KB))

    assert check_suggestion(repo) == (-905 * KB, -5 * KB)
    text = "at everything-else, and 5.0 KB (~5.0 KB) at extras for Ignored files that"
    assert text in preview(repo).section(TITLE)


@pytest.mark.parametrize("main_has_it", [False, True])
def test_git_lfs_content_that_the_history_may_then_leave_out(
    main_has_it: bool, tmp_path: Path, check_suggestion, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitattributes": "*.dat filter=lfs\n"})
    linked = add_worktree(repo, "linked")
    store = Store(linked, repo / ".git" / "lfs")
    content = random_bytes(2000 * KB)
    store.commit("data/a.dat", content)
    store.check_out("data/a.dat", content)
    if main_has_it:
        git(repo, "merge", "-q", "linked")
        write(repo / "data" / "a.dat", content)
    git(repo, "config", "filter.unused.clean", "false")
    turn_filter_on(repo)

    # Without a file up to the Cut-off, the history has the same object already.
    assert check_suggestion(repo) == (-2000 * KB if main_has_it else 0, 0)
    text = (
        "      adds nothing at everything-else, because the history has the same "
        "content of Git LFS\n"
    )
    assert (text in preview(repo).section(TITLE)) != main_has_it


# Where there is no suggestion.


@pytest.mark.parametrize("checkout", ["repo", "linked"])
@pytest.mark.parametrize(
    ("name", "layer"),
    [("results/notes.txt", "small-private"), ("results/sub/new", "unsaved")],
)
def test_no_suggestion_that_moves_a_file_to_a_later_layer(
    checkout: str,
    name: str,
    layer: str,
    repo: Path,
    linked: Path,
    preview,
    preview_json,
) -> None:
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)
    file = write(repo.parent / checkout / name, 10)
    if layer == "unsaved":
        git(file.parent, "add", "-f", file.name)
        git(file.parent, "commit", "-q", "-m", "add a file")
        write(file, 20)

    code, message = reason(preview_json(repo))

    assert code == "holds-earlier-layers"
    place = "the main checkout" if checkout == "repo" else "worktree linked"
    assert message == (
        f"it would move 1 file out of {layer} to a later Layer, such as {name} in "
        f"{place}"
    )
    section = preview(repo).section(TITLE)
    assert f"    No Rule is suggested, because {message}\n" in section


def test_no_suggestion_against_a_rule(repo: Path, linked: Path, preview_json) -> None:
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)
    write(linked / "results" / "b.tmp", b"\0" * 60 * KB)

    code, message = reason(preview_json(repo, rules="\nextras /results/\n"))
    assert code == "overrides-rule"
    assert "line 2: extras /results/" in message
    assert message.endswith("results/a.bin in worktree linked")
    code, message = reason(preview_json(repo, rules="never *.tmp\n"))
    assert code == "brings-back-ignored"
    assert message.endswith("results/b.tmp in worktree linked")


def test_no_suggestion_where_a_rule_leaves_an_unchanged_file_to_the_history(
    repo: Path, preview_json
) -> None:
    # A checkout would write other line endings, so another Rule makes it a copy.
    write(repo / "results" / "same.txt", "one\r\n")
    write(repo / ".gitattributes", "*.txt text\n")
    git(repo, "add", "-f", "results", ".gitattributes")
    git(repo, "commit", "-q", "-m", "add text")
    linked = add_worktree(repo, "linked")
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)

    found = preview_json(repo, rules="never same.txt\n")

    code, message = reason(found)
    assert code == "overrides-rule"
    assert message.endswith("results/same.txt in the main checkout")


def test_no_suggestion_for_a_name_that_cannot_be_printed(
    repo: Path, linked: Path, preview_json
) -> None:
    write(repo / ".git" / "info" / "exclude", "odd*\n")
    write(linked / "odd\n" / "a.bin", b"\0" * 60 * KB)

    assert reason(preview_json(repo))[0] == "name-not-printable"


def test_no_suggestion_where_unsaved_content_may_be_unseen(
    repo: Path, linked: Path, preview_json
) -> None:
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)
    (linked / ".git").write_text("damaged")

    code, message = reason(preview_json(repo))
    assert code == "git-state-unknown"
    assert message.endswith("git failed in worktree linked")


def test_no_suggestion_where_git_fails_in_a_nested_repository(
    repo: Path, linked: Path, preview_json
) -> None:
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)
    nested = make_repo(linked / "results" / "nested", {})
    write(nested / "data.bin", b"\0" * 20 * KB)
    write(nested / ".git" / "config", "not a config")

    code, message = reason(preview_json(repo))
    assert code == "git-state-unknown"
    assert "results/nested in worktree linked" in message


def test_no_suggestion_where_something_cannot_be_read(
    repo: Path, linked: Path, preview_json
) -> None:
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)
    closed = repo / "results" / "closed"
    closed.mkdir(parents=True)
    closed.chmod(0)
    try:
        if closed.stat().st_uid == 0:
            pytest.skip("root can read everything")
        code, message = reason(preview_json(repo))
        assert code == "holds-unreadable"
        assert message.startswith("results/closed/ in the main checkout can't be read")
    finally:
        closed.chmod(0o700)


def test_no_suggestion_that_brings_back_a_bare_repository(
    repo: Path, linked: Path, preview_json
) -> None:
    write(linked / "results" / "a.bin", random_bytes(9000 * KB))
    bare = repo / "results" / ".cache" / "clone.git"
    git(repo, "init", "-q", "--bare", "--template=", str(bare))

    assert reason(preview_json(repo))[0] == "brings-back-ignored"


def test_checkouts_that_were_not_found_are_mentioned(
    repo: Path, linked: Path, preview
) -> None:
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)
    text = "The lines also apply to 1 Checkout not looked at here"
    assert text not in preview(repo).out

    shutil.rmtree(add_worktree(repo, "gone"))

    assert text in preview(repo).out


def test_reason_names_the_worktree_that_has_the_file(
    repo: Path, linked: Path, preview
) -> None:
    write(linked / "results" / "a.bin", b"\0" * 60 * KB)
    write(add_worktree(repo, "other") / "results" / "config.json", 10)

    text = "such as results/config.json in worktree other\n"
    assert text in preview(repo).section(TITLE)


def test_text_fits_a_single_file_too(repo: Path, linked: Path, preview) -> None:
    write(linked / "top.bin", b"\0" * 60 * KB)

    assert "a backup up to everything-else has that content" in preview(repo).out
