"""Failures while an Archive is written, and files that change under it."""

import os
import resource
import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups
from project_helpers import stand_in_program, write

pytestmark = pytest.mark.skipif(shutil.which("age") is None, reason="age not installed")

MB = 1024 * 1024

# Acts for `age` while the Archive is written, but not when a key is only tried out. By
# then the pipe is full, and private-sync waits in the middle of the large file.
WHILE_COPYING = """
import fcntl, select, signal, struct, termios, time

def input_is_waiting():
    size, unchanged = 0, 0
    while unchanged < 10:
        time.sleep(0.01)
        before = size
        size = struct.unpack("i", fcntl.ioctl(0, termios.FIONREAD, b"    "))[0]
        unchanged = unchanged + 1 if size and size == before else 0
        if not size and select.select([0], [], [], 0)[0]:
            return False  # The input has ended.
    return True

if "--encrypt" in sys.argv and input_is_waiting():
    {action}
os.execv(REAL, sys.argv)
"""


@pytest.fixture
def project(home: Path) -> Path:
    """A plain directory with a file that takes several reads, and one after it."""
    write(home / "data" / "large.bin", os.urandom(4 * MB))
    write(home / "data" / "last.txt", "last")
    return home / "data"


@pytest.fixture
def while_copying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def set_action(action: str) -> None:
        program = WHILE_COPYING.replace("{action}", action)
        stand_in_program("age", program, tmp_path, monkeypatch)

    return set_action


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("sys.exit(0)", "gave no reason"),
        ("os.read(0, 1000); sys.exit(0)", "gave no reason"),
        ("sys.exit('age: error: out of luck')", "out of luck"),
        ("os.kill(os.getpid(), signal.SIGKILL)", "gave no reason"),
        (
            "print('age-encryption.org/v1\\n--- x'); os.read(0, 9); sys.exit(0)",
            "gave no reason",
        ),
    ],
)
def test_failure_of_the_tool_leaves_nothing(
    action: str, expected: str, project: Path, backups: Backups, while_copying
) -> None:
    while_copying(action)

    error = backups.fail(project)

    assert "encrypting failed" in error
    assert expected in error


def test_tool_that_ignores_the_end_of_its_input(
    project: Path, tmp_path: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Encrypts only the first part of its input, and exits with 0.
    program = """
        import subprocess
        if "--version" in sys.argv:
            os.execv(REAL, sys.argv)
        content = sys.stdin.buffer.read()[:2_000_000]
        key = int(sys.argv[-1].removeprefix("/dev/fd/"))
        command = [REAL, *sys.argv[1:]]
        sys.exit(subprocess.run(command, input=content, pass_fds=[key]).returncode)
    """
    stand_in_program("age", program, tmp_path, monkeypatch)

    assert "its output is incomplete" in backups.fail(project)


def test_interrupted_run_leaves_nothing(
    project: Path, backups: Backups, while_copying
) -> None:
    while_copying("os.kill(os.getppid(), signal.SIGINT)")

    with pytest.raises(KeyboardInterrupt):
        backups.run(project)

    assert backups.files() == []
    assert backups.leftovers() == []


@pytest.mark.parametrize("encrypt", [True, False])
def test_full_target_leaves_nothing(
    encrypt: bool, project: Path, backups: Backups
) -> None:
    if not encrypt:
        backups.configure(f'path = "{backups.target}"\nencrypt = false', public_key="")
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (MB, limits[1]))
    try:
        backups.fail(project)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)


def test_failed_rename_leaves_nothing(
    project: Path, backups: Backups, while_copying, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A directory with the final name appears after the name was chosen.
    while_copying(
        "import glob; [os.makedirs(p.removesuffix('.partial') + '/x') for p in "
        f"glob.glob({str(backups.target)!r} + '/**/*.partial', recursive=True)]"
    )

    assert "can't write the Archive" in backups.fail(project)


def test_target_that_cannot_be_written(project: Path, backups: Backups) -> None:
    backups.target.chmod(0o500)
    try:
        assert "Permission denied" in backups.fail(project)
    finally:
        backups.target.chmod(0o700)


# Files that change while they are copied. The Archive stays readable.


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("os.truncate(FILE, 1_500_000)", "changed"),
        ("open(FILE, 'ab').write(b'more')", "changed"),
        ("os.utime(FILE)", "changed"),
        ("os.rename(FILE, FILE + '.old'); open(FILE, 'w').write('new')", "changed"),
    ],
)
def test_file_that_changes_is_a_problem(
    change: str,
    code: str,
    project: Path,
    tmp_path: Path,
    backups: Backups,
    while_copying,
) -> None:
    file = project / "large.bin"
    before = file.read_bytes()
    while_copying(change.replace("FILE", repr(str(file))))

    run = backups.run(project)

    assert run.code == 1
    assert "large.bin: " in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.problems == [(code, "main", "large.bin")]
    assert "main/large.bin: " in unpacked.not_included
    copy = (unpacked.root / "main" / "large.bin").read_bytes()
    assert len(copy) == len(before) == unpacked.files["main/large.bin"]["size"]
    assert copy[:MB] == before[:MB]
    assert (unpacked.root / "main" / "last.txt").read_text() == "last"
    if "truncate" in change:
        assert copy.endswith(b"\0" * (len(before) - 1_500_000))
        assert "filled with zeros" in run.out


def test_file_that_vanishes_is_a_note(
    project: Path, tmp_path: Path, backups: Backups, while_copying
) -> None:
    while_copying(f"os.unlink({str(project / 'last.txt')!r})")

    run = backups.run(project)

    assert run.code == 0
    assert "last.txt: was deleted before it could be saved" in run.out
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.notes == [("vanished", "main", "last.txt")]
    assert set(unpacked.files) == {"main/large.bin"}


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        # Following the symlink would leave the Project.
        ("os.rename(DIR, NEW); os.symlink(NEW, DIR)", ("changed", "main", "sub/a.txt")),
        ("os.rename(ROOT, NEW)", ("missing-checkout", "main", None)),
    ],
)
def test_directory_that_goes_away_is_a_problem(
    change: str,
    problem: tuple[str, str, str | None],
    project: Path,
    tmp_path: Path,
    backups: Backups,
    while_copying,
) -> None:
    write(project / "sub" / "a.txt", "a")
    paths = {"DIR": project / "sub", "ROOT": project, "NEW": tmp_path / "new"}
    for name, path in paths.items():
        change = change.replace(name, repr(str(path)))
    while_copying(change)

    run = backups.run(project)

    assert run.code == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    assert problem in unpacked.problems
    assert "main/sub/a.txt" not in unpacked.files


def test_file_replaced_by_a_symlink_is_saved_as_one(
    project: Path, tmp_path: Path, backups: Backups, while_copying
) -> None:
    last = str(project / "last.txt")
    while_copying(f"os.unlink({last!r}); os.symlink('/etc/passwd', {last!r})")

    unpacked = backups.run(project).unpack(tmp_path / "unpacked")

    assert os.readlink(unpacked.root / "main" / "last.txt") == "/etc/passwd"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_file_is_a_problem_only_if_it_was_asked_for(
    project: Path, tmp_path: Path, backups: Backups
) -> None:
    (project / "large.bin").chmod(0)

    run = backups.run(project)

    assert run.code == 1
    assert run.out.count("large.bin: can't be read: Permission denied") == 1
    unpacked = run.unpack(tmp_path / "unpacked")
    assert unpacked.problems == [("unreadable", "main", "large.bin")]
    assert set(unpacked.files) == {"main/last.txt"}
    assert backups.run(project, "--through", "small-private").code == 0
