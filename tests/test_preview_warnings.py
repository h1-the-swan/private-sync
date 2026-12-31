import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from project_helpers import git, make_repo, tree_state, write, write_sparse

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
SIGNATURE = b"SQLite format 3\0"


def make_database(path: Path, *, rows: int = 0, wal: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    if wal:
        connection.execute("pragma journal_mode=wal")
    connection.execute("create table entry (content text)")
    connection.executemany("insert into entry values (?)", [("x" * 1000,)] * rows)
    connection.commit()
    connection.close()
    return path


# SQLite databases that a Cut-off leaves out.


def test_databases_are_named_with_the_cut_offs_that_leave_them_out(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.db\nbuild/\n", "a": 1})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    # The name doesn't matter, only the signature.
    make_database(repo / "committed.dat")
    git(repo, "add", "committed.dat")
    git(repo, "commit", "-q", "-m", "database")
    make_database(repo / "unsaved.dat")
    make_database(repo / "small.db")
    make_database(repo / "large.db", rows=50, wal=True)
    make_database(linked / "large.db", rows=50)
    make_database(repo / "build" / "sub" / "app.db")
    make_database(repo / "scratch" / "old.db")
    make_database(repo / "single.db")
    write(repo / "not-a-database.db", 20 * KB)
    rules = "never scratch/\nnever single.db\n"
    write(repo / ".private-sync-rules", rules)
    before = tree_state(repo)

    result = preview(repo)

    assert result.code == 0
    assert tree_state(repo) == before
    groups: dict[str, set[str]] = {}
    title = ""
    for line in result.section("SQLite databases").splitlines():
        if line.startswith("    "):
            groups[title].add(line.strip().split(": ")[0])
        else:
            title = line.strip(" :")
            groups[title] = set()
    assert groups == {
        "Left out by unsaved": {"committed.dat"},
        "Left out by unsaved and history": {"small.db"},
        "Left out by unsaved, history and small-private": {"large.db"},
        "Left out by unsaved, history, small-private and everything-else": {"large.db"},
        "Left out by every Cut-off, because they are Ignored": {
            "build/sub/app.db",
            "scratch/old.db",
            "single.db",
        },
    }


def test_nothing_is_said_when_every_cut_off_includes_the_databases(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {"a": 1})
    make_database(repo / "unsaved.db")

    assert "SQLite" not in preview(repo).out


def test_many_databases_are_grouped_and_cut(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.db\n"})
    for name in ("one", "two"):
        git(repo, "worktree", "add", "-q", "--orphan", str(tmp_path / name))
        write(tmp_path / name / ".gitignore", "*.db\n")
    for checkout in (repo, tmp_path / "one", tmp_path / "two"):
        write(checkout / "app.db", SIGNATURE)
        for number in range(4):
            write(checkout / "old" / f"{number}.db", SIGNATURE + b"\0" * number)

    section = preview(repo, "--top", "3").section("SQLite databases")

    assert "old/3.db (in 3 Checkouts): 57 B" in section
    assert "and 2 more, 96 B in all" in section


def test_large_ignored_directory_is_searched_only_in_part(
    tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    write(project / "data" / "app.db", SIGNATURE * 32)
    for number in range(1200):
        write(project / "data" / "sub" / str(number), b"")
    write(project / "data" / "sub" / "zzz" / "deep.db", SIGNATURE * 32)
    write(project / ".private-sync-rules", "never data/\n")

    section = preview(project).section("SQLite databases")

    assert "data/app.db" in section
    assert "deep.db" not in section
    assert "Only the first 1,000 entries of data/ were searched" in section


# History.


def test_very_large_history(tmp_path: Path, preview) -> None:
    source = make_repo(tmp_path / "source", {"a": 1})
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth=1", source.as_uri(), str(clone))
    pack = clone / ".git" / "objects" / "pack" / f"pack-{'0' * 40}.pack"
    write_sparse(pack, 499)
    before = preview(clone)
    write_sparse(pack, 501)

    result = preview(clone)

    assert result.code == 0
    assert "history" not in before.section("Warnings")
    assert "history is very large (~501." in result.section("Warnings")


# Rules without an effect.


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = make_repo(
        tmp_path / "repo",
        {
            ".gitignore": "*.log\ndata/\nnode_modules/\n",
            "docs/a.md": 10,
            "docs/sub/b.md": 10,
            "src/same.py": 10,
        },
    )
    write(repo / "run.log", 10)
    write(repo / "src" / "new.py", 10)
    write(repo / "data" / "raw" / "a.csv", 10)
    write(repo / "node_modules" / "pkg" / "index.js", 10)
    (repo / "empty").mkdir()
    return repo


def warnings_for(repo: Path, preview, *rules: str) -> str:
    write(repo / ".private-sync-rules", "\n".join(rules) + "\n")
    result = preview(repo)
    assert result.code == 0
    return result.section("Warnings")


@pytest.mark.parametrize(
    "rule",
    [
        "never *.log",
        "never src/",
        "never data/",
        "never data/raw/a.csv",
        "never node_modules/",
        "extras /data/raw/",
        "small-private *.js",
        # The Layer it is in already.
        "small-private *.log",
    ],
)
def test_rules_with_an_effect_give_no_warning(rule: str, repo: Path, preview) -> None:
    assert warnings_for(repo, preview, rule) == ""


@pytest.mark.parametrize("rule", ["never /a.tmp", "extras empty/", "never /empty/"])
def test_rule_that_matches_nothing(rule: str, repo: Path, preview) -> None:
    assert warnings_for(repo, preview, "never *.log", rule) == (
        f"  line 2: {rule} matches no file\n"
    )


@pytest.mark.parametrize(
    "rule", ["never *.md", "never docs/", "extras docs/", "never /docs/sub"]
)
def test_rule_that_matches_only_clean_tracked_files(
    rule: str, repo: Path, preview
) -> None:
    assert (
        f"line 1: {rule} matches only tracked files without changes. They stay in "
        "history"
    ) in warnings_for(repo, preview, rule)


@pytest.mark.parametrize(
    "rules",
    [
        ("never *.log", "extras *.log"),
        ("never /data/", "never data"),
        ("extras data/raw/a.csv", "small-private data/"),
        ("small-private src/", "never *.py"),
    ],
)
def test_rule_that_later_ones_always_override(
    rules: tuple[str, str], repo: Path, preview
) -> None:
    assert warnings_for(repo, preview, *rules) == (
        f"  line 1: {rules[0]} has no effect, because later Rules decide about "
        "everything it matches\n"
    )


def test_rule_that_may_match_where_nothing_was_searched(repo: Path, preview) -> None:
    below_rule = warnings_for(repo, preview, "extras /data/raw/", "never /data/")
    below_built_in = warnings_for(repo, preview, "never *.js")

    assert "line 1: extras /data/raw/ matches no file" in below_rule
    assert "data/ wasn't searched, because it is Ignored" in below_rule
    assert "node_modules/ wasn't searched, because it is Ignored" in below_built_in


def test_rule_that_may_match_in_a_checkout_that_was_not_looked_at(
    repo: Path, tmp_path: Path, preview
) -> None:
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    write(linked / "only-here.log", 10)
    write(repo / ".private-sync-rules", "never only-here.log\n")

    everywhere = preview(repo)
    without = preview(repo, "--no-worktrees")
    shutil.rmtree(linked)
    missing = preview(repo)

    assert everywhere.section("Warnings") == ""
    assert "matches no file" in without.section("Warnings")
    assert "1 Checkout wasn't looked at" in without.section("Warnings")
    assert missing.code == 1
    assert "1 Checkout wasn't looked at" in missing.section("Warnings")


def test_rule_that_leaves_out_only_a_worktree_inside_it_matches_nothing(
    repo: Path, preview
) -> None:
    git(repo, "worktree", "add", "-q", str(repo / "trees" / "one"))
    write(repo / "trees" / "one" / "new.txt", 10)

    assert "matches no file" in warnings_for(repo, preview, "never /trees/")


# Problems stay problems.


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_only_problems_change_the_exit_code(repo: Path, preview) -> None:
    write_sparse(repo / "big.log", 120)
    make_database(repo / "app.log")
    write(repo / ".private-sync-rules", "never *.tmp\n")
    warned = preview(repo)
    write(repo / "closed.log", 10).chmod(0)

    result = preview(repo)

    assert warned.code == 0
    for title in ("Warnings", "Large content", "SQLite databases"):
        assert warned.section(title)
    assert result.code == 1
