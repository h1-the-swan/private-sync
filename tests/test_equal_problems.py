"""Problems that differ only in their place, which the output shows once."""

import json
import shutil
import time
from pathlib import Path

import pytest
from archive_forgery import Forgery
from backup_helpers import Backups
from project_helpers import git, make_repo, write

from private_sync.cli import main
from private_sync.equal_problems import (
    Problem,
    describe_problems,
    group_equal,
)

COPIED = (
    "all files are split by size, and an Archive that includes history has a copy of "
    "the git directory. "
)
NAMES = [f"lib{number:02}" for number in range(12)]


@pytest.fixture
def repo(home: Path) -> Path:
    return make_repo(home / "api", {"a.txt": "a"})


def broken(repo: Path, content: str = "garbage\n") -> Path:
    """Make git refuse a repository."""
    write(repo / ".git" / "refs" / "heads" / "broken", content)
    return repo


@pytest.fixture
def dozen(repo: Path) -> Path:
    """A Project with a dozen nested repositories that git can't use."""
    for name in NAMES:
        broken(make_repo(repo / name, {"b.txt": name}))
    return repo


def lines(section: str) -> list[str]:
    return [line.removeprefix("  ") for line in section.splitlines()]


def test_preview_and_backup_show_equal_problems_once(
    dozen: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    counted, run = preview(dozen), backups.run(dozen)

    assert (counted.code, run.code) == (1, 1)
    # Nothing else lists those of `preview`, so more of them are shown.
    more = "  and 7 more, all listed in NOT-INCLUDED.md in the Archive"
    all_places = [f"  - {name}" for name in NAMES]
    for output, shown in ((counted, all_places), (run, [*all_places[:5], more])):
        problem, *places = lines(output_section(output.out, "Problems"))
        assert problem.startswith(f"{COPIED}git failed: `git ")
        assert places == shown
    unpacked = run.unpack(tmp_path / "unpacked")
    # The documents and data for programs have every one.
    assert len(unpacked.problems) == 12
    assert unpacked.not_included.count("git failed") == 1
    problems = unpacked.not_included.partition("## Problems\n\n")[2].splitlines()
    assert problems[0].startswith(f"- {COPIED}")
    assert problems[1:13] == [f"  - main/{name}" for name in NAMES]


def output_section(out: str, title: str) -> str:
    rest = out.partition(f"\n{title}")[2].partition(":\n")[2]
    return rest.partition("\n\n")[0]


def test_commands_that_read_an_archive_show_equal_problems_once(
    dozen: Path, tmp_path: Path, backups: Backups
) -> None:
    archive = backups.run(dozen).archive
    key = ("--key", str(backups.key_file))
    new = tmp_path / "new"

    verified = backups.verify(archive)
    restored = backups.restore(archive, new)
    compared = backups.outcome("compare", str(archive), str(dozen), *key)

    for outcome in (verified, restored, compared):
        section = output_section(outcome.out, "Problems from when it was saved")
        problem, *places = lines(section)
        assert problem.startswith(f"{COPIED}git failed: `git ")
        assert places == [
            *(f"  - main/{name}" for name in NAMES[:5]),
            "  and 7 more, all listed in NOT-INCLUDED.md in the Archive",
        ]
    # Nothing else lists these, so more of them are shown.
    lost = "refs that git couldn't read, or whose objects are missing, aren't restored"
    for outcome, title, root in (
        (verified, "Problems that a restore would have", dozen),
        (restored, "Problems while restoring", new / "api"),
    ):
        problem, *places = lines(output_section(outcome.out, title))
        assert problem == f"{lost}: refs/heads/broken"
        assert places == [f"  - {root / name}" for name in NAMES]
    text = "Staged content isn't compared, because git couldn't use the repository"
    assert compared.out.count(text) == 1
    assert compared.out.count("Commits can't be compared: ") == 1
    listed = "".join(f"\n  - {dozen / name}" for name in NAMES)
    assert compared.out.count(listed) == 2


def test_other_causes_stay_apart(repo: Path, preview) -> None:
    for name in ("one", "two"):
        broken(make_repo(repo / name, {"b.txt": name}))
    nested = make_repo(repo / "three", {"b.txt": "b"})
    write(nested / ".git" / "config", "no config\n")

    problems = lines(output_section(preview(repo).out, "Problems"))

    assert problems[1:3] == ["  - one", "  - two"]
    assert "ignoring broken ref" in problems[0]
    # A problem in a single place keeps to one line.
    assert all(line.startswith("three: ") for line in problems[3:])
    assert "bad config" in problems[-1]


def test_missing_worktrees_with_the_same_reason(
    repo: Path, tmp_path: Path, preview
) -> None:
    for name in ("one", "two"):
        git(repo, "worktree", "add", "-q", str(tmp_path / name))
        shutil.rmtree(tmp_path / name)

    assert lines(output_section(preview(repo).out, "Problems")) == [
        "its files can't be saved, because its directory doesn't exist",
        f"  - missing worktree one at {tmp_path / 'one'}",
        f"  - missing worktree two at {tmp_path / 'two'}",
    ]


def test_message_of_git_that_names_the_repository(
    repo: Path, monkeypatch: pytest.MonkeyPatch, preview
) -> None:
    for name in ("one", "two"):
        make_repo(repo / name, {"b.txt": name})
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

    out = preview(repo).out

    places = f"    - {repo}\n    - one\n    - two\n"
    assert f"The others have their own:\n{places}" in out
    assert out.count(f"safe.directory {repo}\n") == out.count("dubious ownership")
    assert f"safe.directory {repo / 'one'}\n" not in out


@pytest.mark.parametrize(
    "first, second, are_equal",
    [
        ("bad object " + "a" * 40, "bad object " + "b" * 40, True),
        ("bad object " + "a" * 64, "bad object " + "b" * 64, True),
        (f".git/objects/aa/{'1' * 38}", f".git/objects/bb/{'2' * 38}", True),
        ("in '/p/one'", "in '/p/two'", True),
        ("in /p/one/.git. More", "in /p/two/.git. More", True),
        ("/p/one/../.git/modules/one", "/p/two/../.git/modules/two", True),
        ("../.git/modules/one", "../.git/modules/two", True),
        ("../../.git/modules/p/one/objects", ".git/modules/two/objects", True),
        (".git/modules/one-old", ".git/modules/two-old", False),
        (".git/modules/other/one", ".git/modules/other/two", False),
        ("in /p/one-old", "in /p/two-old", False),
        ("in /p/one", "in /p/other", False),
        ("bad ref refs/heads/one", "bad ref refs/heads/two", False),
        ("bad object abc1234", "bad object abc1235", False),
        ("exit code 1", "exit code 2", False),
    ],
)
def test_what_counts_as_equal(first: str, second: str, are_equal: bool) -> None:
    problems = [Problem(first, "one", "/p/one"), Problem(second, "two", "/p/two")]

    assert len(group_equal(problems)) == (1 if are_equal else 2)


def test_json_has_an_entry_for_each(
    dozen: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["preview", str(dozen), "--json", "--top", "12"]) == 1

    problems = json.loads(capsys.readouterr().out)["preview"]["problems"]["items"]
    assert [item["path"] for item in problems] == NAMES
    assert all(item["message"].startswith(COPIED) for item in problems)


def test_credentials_stay_out_of_grouped_messages(
    repo: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    for name in ("one", "two"):
        nested = make_repo(repo / name, {"b.txt": name})
        secret = "https://me:hunter2@example.com/a"
        write(nested / ".git" / "HEAD", "ref: refs/heads/main\n")
        write(nested / ".git" / "packed-refs", f"{secret}\n")

    run = backups.run(repo)

    unpacked = run.unpack(tmp_path / "unpacked")
    for out in (preview(repo).out, run.out, backups.verify(run.archive).out,
                unpacked.not_included, json.dumps(unpacked.manifest)):  # fmt: skip
        assert "[removed]@example.com" in out
        assert "hunter2" not in out


def test_archive_with_the_messages_of_an_older_version(
    dozen: Path, tmp_path: Path, backups: Backups
) -> None:
    backups.without_encryption()
    forgery = Forgery(backups.run(dozen).archive)
    old = "git failed: bad\x1b[2J in {}. A backup copies the git directory as it is"

    def change(manifest: dict) -> None:
        for problem in manifest["problems"]:
            problem["message"] = old.format(dozen / problem["path"])

    forgery.change_manifest(change)
    outcome = backups.verify(forgery.write(tmp_path / "old.tar.gz"))

    section = output_section(outcome.out, "Problems from when it was saved")
    message, others, *places = lines(section)
    first = dozen / NAMES[0]
    assert message == old.format(first).replace("\x1b", "\\033")
    assert others.endswith("The others have their own:")
    assert places[0] == f"  - main/{NAMES[0]}"


@pytest.mark.parametrize("text", [".git/modules/", "../", "{path}", "aa/", "a" * 40])
def test_time_for_a_forged_problem(text: str) -> None:
    path = "/a" * 100_000
    message = text.format(path=path) * (2 if text == "{path}" else 100_000)
    start = time.monotonic()

    describe_problems([Problem(message, "a", path) for _ in range(5)])

    assert time.monotonic() - start < 5


@pytest.mark.parametrize("cut_off", ["unsaved", "history"])
def test_repository_that_git_cannot_use_at_a_cut_off(
    cut_off: str, repo: Path, tmp_path: Path, backups: Backups
) -> None:
    broken(repo)

    run = backups.run(repo, "--through", cut_off)
    unpacked = run.unpack(tmp_path / "unpacked")
    verified = backups.verify(run.archive)

    # The copy is only in the second, and the text is true for both.
    is_copied = cut_off == "history"
    assert (unpacked.root / "git" / "directory").exists() is is_copied
    where = f"{repo}: " if is_copied else ""
    assert f"\n- {where}{COPIED}git failed: " in unpacked.not_included
    for output in (run, verified):
        assert f"\n  {where}{COPIED}git failed: " in output.out


def test_document_has_every_message_in_full(
    repo: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("one", "two"):
        make_repo(repo / name, {"b.txt": name})
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

    run = backups.run(repo)
    monkeypatch.delenv("GIT_TEST_ASSUME_DIFFERENT_OWNER")

    document = run.unpack(tmp_path / "unpacked").not_included
    assert "The others have their own" in run.out
    assert "The others have their own" not in document
    for root in (repo, repo / "one", repo / "two"):
        assert f"safe.directory {root}\n" in document


def test_git_state_that_is_not_saved() -> None:
    def shown(*problems: tuple[str, str]) -> list[str]:
        found = [
            Problem(f"{what} isn't saved: it broke", place, code="git-state-not-saved")
            for place, what in problems
        ]
        (item,) = describe_problems(found)
        return item.splitlines()

    assert shown(("one", "staged content"), ("two", "staged content")) == [
        "staged content isn't saved: it broke",
        "- one",
        "- two",
    ]
    assert shown(("", "hooks/a"), ("two", "hooks/b")) == [
        "some of git's state isn't saved: it broke",
        "- hooks/a",
        "- two: hooks/b",
    ]


def test_old_message_about_missing_worktrees() -> None:
    old = "missing worktree {0} at /w/{0}: its directory doesn't exist"
    problems = [Problem(old.format(it), code="missing-worktree") for it in "ab"]

    assert describe_problems(problems) == [
        "its directory doesn't exist\n"
        "- missing worktree a at /w/a\n"
        "- missing worktree b at /w/b"
    ]
