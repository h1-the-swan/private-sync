"""Deleting old Archives on a Target with `keep`."""

import os
import shutil
import signal
from collections.abc import Callable
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import git, make_repo, write

pytestmark = pytest.mark.skipif(shutil.which("age") is None, reason="age not installed")


@pytest.fixture
def project(home: Path) -> Path:
    return write(home / "code" / "api" / "a.txt", "a").parent


@pytest.fixture
def folder(project: Path, backups: Backups) -> Path:
    """The Repo Folder of the Project."""
    return backups.run(project, "--through", "unsaved").archive.parent


def keep(backups: Backups, number: int) -> None:
    backups.configure(f'path = "{backups.target}"\nkeep = {number}')


def old(folder: Path, *names: str) -> list[Path]:
    return [write(folder / name, "an old Archive") for name in names]


def archives(year: int, *days: int, ending: str = "extras.tar.gz.age") -> list[str]:
    return [f"api_{year}-01-{day:02}T093000Z_{ending}" for day in days]


def test_the_newest_archives_are_kept(
    project: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 3)
    found = old(folder, *archives(2020, 4, 1, 3, 2))

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert [path.exists() for path in found] == [True, False, True, False]
    assert run.archive.exists()
    assert (
        "Deleted older Archives. The Target keeps 3 of this kind:\n"
        "  api_2020-01-01T093000Z_extras.tar.gz.age\n"
        "  api_2020-01-02T093000Z_extras.tar.gz.age\n"
    ) in run.out


def test_nothing_is_deleted_without_keep(
    project: Path, folder: Path, backups: Backups
) -> None:
    found = old(folder, *archives(2020, *range(1, 29)))

    run = backups.run(project)

    assert run.code == 0
    assert all(path.exists() for path in found)
    assert "older" not in run.out


def test_fewer_archives_than_the_number_to_keep(
    project: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 10**30)
    found = old(folder, *archives(2020, 1, 2))

    run = backups.run(project)

    assert run.code == 0
    assert all(path.exists() for path in found)
    assert "older" not in run.out


def test_real_archives_with_a_number_of_one(project: Path, backups: Backups) -> None:
    keep(backups, 1)
    first = backups.run(project)
    second = backups.run(project)

    assert backups.files() == [second.archive]
    assert first.archive.name in second.out
    assert backups.verify(second.archive).code == 0
    assert backups.leftovers() == []


def test_each_cut_off_and_worktree_setting_counts_separately(
    project: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 1)
    kinds = [
        f"{layer}{worktrees}.tar.gz.age"
        for layer in ("unsaved", "history", "small-private", "everything-else")
        for worktrees in ("", "_no-worktrees")
    ]
    others = [
        path
        for kind in [*kinds, "extras.tar.gz.age"]
        for path in old(folder, *archives(2020, 1, 2, ending=kind))
    ]
    same = old(folder, *archives(2020, 1, 2, ending="extras_no-worktrees.tar.gz.age"))

    assert backups.run(project, "--no-worktrees").code == 0

    assert all(path.exists() for path in others)
    assert not any(path.exists() for path in same)

    assert backups.run(project, "--through", "small-private").code == 0

    kept = [path for path in others if path.exists()]
    assert [path for path in others if path not in kept] == [
        folder / name
        for name in archives(2020, 1, 2, ending="small-private.tar.gz.age")
    ]


def test_encrypted_and_unencrypted_archives_count_together(
    project: Path, folder: Path, backups: Backups
) -> None:
    plain = old(folder, *archives(2020, 1, 3, ending="extras.tar.gz"))
    encrypted = old(folder, *archives(2020, 2, 4))
    keep(backups, 3)

    first = backups.run(project)

    assert first.code == 0
    assert [path.exists() for path in plain] == [False, True]
    assert [path.exists() for path in encrypted] == [False, True]

    first.archive.rename(folder / archives(2020, 5)[0])
    settings = f'path = "{backups.target}"\nkeep = 1\nencrypt = false'
    backups.configure(settings, public_key="")
    run = backups.run(project)

    assert run.archive.name.endswith("_extras.tar.gz")
    assert [path for path in backups.files() if "extras" in path.name] == [run.archive]


OTHER_FILES = [
    "HOW-TO-RESTORE.txt.bak",
    "notes.txt",
    "api_2020-01-01T093000Z_extras.tar.gz.age.partial",
    "api_2020-01-01T093000Z_extras.tar.gz (1).age",
    "api_2020-01-01T093000Z_extras.tar (1).gz.age",
    "api_2020-01-01T093000Z_extras (1).tar.gz.age",
    "api_2020-01-01T093000Z_extras.tar.gz.age (1)",
    "api_2020-01-01T093000Z_extras.tar.gz.age.bak",
    "api_2020-01-01T093000Z_extras.tar.gz.age\n",
    "api_2020-01-01T093000Z_extras.tar.gz.gpg",
    "api_2020-01-01T093000Z_EXTRAS.tar.gz.age",
    "api_2020-01-01T093000Z_extras_important.tar.gz.age",
    "api_2020-01-01T093000Z_extras_extras.tar.gz.age",
    "api_2020-01-01T093000Z_.tar.gz.age",
    "api_2020-01-01T093000Z.tar.gz.age",
    "api_2020-01-01T093000_extras.tar.gz.age",
    "api_2020-1-1T093000Z_extras.tar.gz.age",
    "api_2020-01-1T093000Z_extras.tar.gz.age",
    "api_2020-13-01T093000Z_extras.tar.gz.age",
    "api_2020-02-30T093000Z_extras.tar.gz.age",
    "api_2020-01-01T09300Z_extras.tar.gz.age",
    "api_2020-01-01T0930000Z_extras.tar.gz.age",
    "api_2020-01-01t093000z_extras.tar.gz.age",
    "api_ 2020-01-01T093000Z_extras.tar.gz.age",
    "api_\u0662020-01-01T093000Z_extras.tar.gz.age",
    "api_202\u0660-01-01T093000Z_extras.tar.gz.age",
    "api__2020-01-01T093000Z_extras.tar.gz.age",
    "api_old_2020-01-01T093000Z_extras.tar.gz.age",
    "api_api_2020-01-01T093000Z_extras.tar.gz.age",
    "api_2020-01-01T093000Z_2020-01-01T093000Z_extras.tar.gz.age",
    "api_2020-01-01T093000Z_extras_2020-01-01T093000Z_extras.tar.gz.age",
    "API_2020-01-01T093000Z_extras.tar.gz.age",
    "Copy of api_2020-01-01T093000Z_extras.tar.gz.age",
    ".api_2020-01-01T093000Z_extras.tar.gz.age",
    "2020-01-01T093000Z_extras.tar.gz.age",
    "_2020-01-01T093000Z_extras.tar.gz.age",
    "api_extras.tar.gz.age",
    "api__extras.tar.gz.age",
]


def test_files_with_other_names_are_not_touched(
    project: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 1)
    others = old(folder, *OTHER_FILES, os.fsdecode(b"api_\xff_extras.tar.gz.age"))
    [archive] = old(folder, *archives(2020, 1))

    run = backups.run(project)

    assert run.code == 0
    assert not archive.exists()
    assert [path.name for path in others if not path.exists()] == []
    assert run.out.count("\n  ") == 1


@pytest.mark.parametrize(
    "name",
    [
        "api_2020-01-01T093000Z_extras",
        "api_2020-01-01T093000Z_extras.tar.gz.age",
        "api_no-worktrees",
        "a[bc]*.?+(x)",
        "caf\u00e9 {0} %Y",
        os.fsdecode(b"\xff_x"),
        "_",
    ],
)
def test_project_with_a_misleading_name(
    name: str, home: Path, backups: Backups
) -> None:
    keep(backups, 1)
    project = write(home / name / "a.txt", "a").parent
    first = backups.run(project, "--through", "unsaved").archive
    if not first.parent.exists():  # The output quotes the path.
        [first] = backups.files()
    folder = first.parent
    [same, other] = old(
        folder,
        f"{name}_2020-01-01T093000Z_extras.tar.gz.age",
        "api_2020-01-01T093000Z_extras.tar.gz.age",
    )

    assert backups.run(project).code == 0

    assert not same.exists()
    assert other.exists()
    assert first.exists()


def test_only_the_folder_of_the_project_itself(
    project: Path, home: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 1)
    inner = write(project / "api" / "a.txt", "a").parent
    [name] = archives(2020, 1)
    others = [
        path
        for place in (
            folder / "api",
            folder / "old",
            folder.parent,
            folder.parent / "web",
            backups.target,
            backups.target / "another-machine" / "code" / "api",
        )
        for path in old(place, name)
    ]
    [own] = old(folder, name)

    assert backups.run(project).code == 0
    assert not own.exists()
    assert all(path.exists() for path in others)

    [own] = old(folder, name)
    assert backups.run(inner).code == 0
    assert own.exists()
    assert [path.exists() for path in others] == [False] + [True] * 5


def test_only_regular_files_count(
    project: Path, tmp_path: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 2)
    elsewhere = write(tmp_path / "elsewhere.age", "an Archive that was moved away")
    link, dangling, directory, pipe, kept, surplus = (
        folder / name for name in archives(2020, 6, 5, 4, 3, 2, 1)
    )
    link.symlink_to(elsewhere)
    dangling.symlink_to(tmp_path / "missing")
    write(directory / "a.txt", "a")
    os.mkfifo(pipe)
    old(folder, kept.name, surplus.name)

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert elsewhere.exists()
    assert link.is_symlink() and dangling.is_symlink()
    assert (directory / "a.txt").exists()
    assert pipe.exists()
    assert kept.exists()
    assert not surplus.exists()


@pytest.mark.parametrize("level", [0, 1])
def test_symlink_to_the_folder_of_another_project(
    level: int, project: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 1)
    link = [folder, folder.parent][level]
    real = backups.target / "real"
    link.rename(real)
    link.symlink_to(real)
    found = old(folder, *archives(2020, 1, 2))

    run = backups.run(project)

    assert run.code == 0
    assert all(path.exists() for path in found)
    assert f"No older Archives were deleted: {link} is a symlink" in run.out


def test_target_may_be_a_symlink_itself(
    project: Path, tmp_path: Path, folder: Path, backups: Backups
) -> None:
    [found] = old(folder, *archives(2020, 1))
    (tmp_path / "link").symlink_to(backups.target)
    backups.configure(f'path = "{tmp_path / "link"}"\nkeep = 1')

    assert backups.run(project).code == 0

    assert not found.exists()


# Which runs delete anything.


def test_nothing_is_deleted_after_a_run_with_a_problem(
    project: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 1)
    found = old(folder, *archives(2020, 1, 2))
    secret = write(project / "secret.txt", "x")
    secret.chmod(0)

    run = backups.run(project)

    assert run.code == 1
    assert all(path.exists() for path in found)
    assert "older" not in run.out

    secret.unlink()
    os.mkfifo(project / "pipe")  # Only a note.
    run = backups.run(project)

    assert run.code == 0
    assert "Notes" in run.out
    assert not any(path.exists() for path in found)


@pytest.mark.parametrize("left", ["nothing", "directories", "ignored files", "pipe"])
def test_plain_directory_without_any_content(
    left: str, project: Path, folder: Path, backups: Backups, preview
) -> None:
    keep(backups, 1)
    found = old(folder, *archives(2020, 1, 2))
    # As if the drive with the files isn't mounted.
    (project / "a.txt").unlink()
    if left == "directories":
        (project / "empty" / "deeper").mkdir(parents=True)
    elif left == "ignored files":
        write(project / "node_modules" / "a.js", "made again")
    elif left == "pipe":
        os.mkfifo(project / "pipe")

    counted, run = preview(project), backups.run(project)

    assert (counted.code, run.code) == (1, 1)
    for text in (counted.section("Problems"), run.out):
        assert "nothing here to save" in text
    assert all(path.exists() for path in found)
    assert "older" not in run.out
    # With content in a Layer that the Cut-off leaves out, that is as asked.
    write(project / "b.txt", "b")
    assert backups.run(project, "--through", "unsaved").code == 0


@pytest.mark.parametrize("is_bare", [False, True])
def test_repository_without_any_content(
    is_bare: bool, home: Path, tmp_path: Path, backups: Backups, preview
) -> None:
    keep(backups, 1)
    repo = make_repo(home / "code" / "api", {"a.txt": "a"})
    first = backups.run(repo).archive
    shutil.rmtree(repo)
    git(home, "init", "-q", *["--bare"] * is_bare, str(repo))

    counted, run = preview(repo), backups.run(repo)

    assert (counted.code, run.code) == (0, 0)
    for text in (counted.section("Notes"), run.out):
        assert "nothing here to save" in text
    assert first.exists()
    assert "older" not in run.out
    restored = backups.restore(run.archive, tmp_path / "new")
    assert restored.code == 0

    if not is_bare:
        write(repo / "b.txt", "b")
        run = backups.run(repo)
        assert run.code == 0
        assert not first.exists()


def test_repository_with_nothing_but_a_nested_one(home: Path, backups: Backups) -> None:
    repo = make_repo(home / "code" / "api", {})
    make_repo(repo / "vendor" / "lib", {"a.txt": "a"})

    assert "nothing here to save" not in backups.run(repo).out


def test_nothing_is_deleted_if_nothing_was_saved(
    project: Path, folder: Path, backups: Backups, while_copying
) -> None:
    keep(backups, 1)
    old(folder, *archives(2020, 1, 2))

    backups.fail(project, "--max-size", "0B")
    write(project / "large.bin", os.urandom(4 * 1024 * 1024))
    while_copying("sys.exit(1)")
    backups.fail(project)


def test_archives_that_are_not_older_are_left_alone(
    project: Path, folder: Path, backups: Backups
) -> None:
    # The clock went backwards, or another run finished in the meantime.
    keep(backups, 2)
    later = old(folder, *archives(2999, 1, 2, 3))
    earlier = old(folder, *archives(2020, 1, 2))

    run = backups.run(project)

    assert run.code == 0
    assert run.archive.exists()
    assert all(path.exists() for path in later)
    assert [path.exists() for path in earlier] == [False, True]
    assert "Kept 3 other Archives of this kind without an earlier date" in run.out
    assert "check this computer's clock" in run.out


# Failures and signals. The new Archive is saved, so the exit code is 0.


@pytest.fixture
def deleting(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Sets what happens before an old Archive with a certain date is deleted."""
    unlink = os.unlink

    def set_action(date: str, action: Callable[[], None]) -> None:
        def act_and_unlink(path, **options) -> None:
            if f"api_{date}" in os.fspath(path):
                action()
            unlink(path, **options)

        monkeypatch.setattr(os, "unlink", act_and_unlink)

    return set_action


def test_archive_that_cannot_be_deleted(
    project: Path, folder: Path, backups: Backups, deleting
) -> None:
    keep(backups, 1)
    found = old(folder, *archives(2020, 1, 2, 3))

    def fail() -> None:
        raise PermissionError(1, "Operation not permitted")

    deleting("2020-01-02", fail)

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert run.archive.exists()
    assert [path.exists() for path in found] == [False, True, False]
    deleted, failed = run.out.split("Older Archives that couldn't be deleted")
    assert found[0].name in deleted and found[2].name in deleted
    assert f"{found[1].name}: Operation not permitted" in failed
    assert found[1].name not in deleted


def test_archive_that_someone_else_deletes(
    project: Path, folder: Path, backups: Backups, deleting
) -> None:
    keep(backups, 1)
    found = old(folder, *archives(2020, 1, 2))
    deleting("2020-01-01", lambda: os.remove(found[0]))

    run = backups.run(project)

    assert run.code == 0
    assert found[0].name not in run.out
    assert found[1].name in run.out


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP", "SIGINT"])
def test_signal_while_deleting(
    name: str, project: Path, folder: Path, backups: Backups, deleting
) -> None:
    keep(backups, 1)
    found = old(folder, *archives(2020, 1, 2, 3, 4))
    deleting("2020-01-02", lambda: os.kill(os.getpid(), signal.Signals[name]))

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert run.archive.exists()
    assert [path.exists() for path in found] == [False, False, True, True]
    assert found[1].name in run.out
    assert "Stopped before deleting 2 older Archives" in run.out
    assert backups.leftovers() == []
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler

    assert backups.run(project).code == 0
    assert not any(path.exists() for path in found)


def test_new_archive_that_disappears(
    project: Path, folder: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep(backups, 1)
    found = old(folder, *archives(2020, 1))
    rename = os.rename

    def rename_and_empty(source, destination) -> None:
        rename(source, destination)
        os.truncate(destination, 0)

    monkeypatch.setattr(os, "rename", rename_and_empty)

    run = backups.run(project)

    assert found[0].exists()
    assert "No older Archives were deleted: the new Archive isn't" in run.out


def test_project_stays_locked_while_deleting(
    project: Path, folder: Path, backups: Backups, deleting
) -> None:
    keep(backups, 1)
    old(folder, *archives(2020, 1))
    others = []

    def run_another() -> None:
        others.append(backups.finish(backups.start(project)))

    deleting("2020-01-01", run_another)

    assert backups.run(project).code == 0
    [other] = others
    assert other.code == 2
    assert "another backup of this Project is running" in other.err


def test_deleted_archives_are_listed_if_the_summary_cannot_be_printed(
    project: Path, folder: Path, backups: Backups
) -> None:
    keep(backups, 1)
    found = old(folder, *archives(2020, 1, 2))

    with open("/dev/full", "w") as full:
        run = backups.finish(backups.start(project, stdout=full))

    assert run.code == 0
    assert "the Archive was saved" in run.err
    assert all(path.name in run.err for path in found)
