"""What `backup` says about the free space on the Target."""

import errno
import resource
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from backup_helpers import Backups
from lfs_helpers import Store
from project_helpers import git, make_repo, random_bytes, tree_state, write

from private_sync import contents, free_space
from private_sync.stop_signals import Stopped

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("age") is None,
    reason="git or age not installed",
)

KB = 1024
MB = 1024 * KB
GB = 1024 * MB


class Disk:
    """Stands in for the file system of the Target, with the space it reports."""

    def __init__(self) -> None:
        self.total = 100 * GB
        self.free = 50 * GB
        self.asked: list[Path] = []

    def usage(self, path: Path) -> shutil._ntuple_diskusage:
        self.asked.append(Path(path))
        used = self.total - self.free
        return shutil._ntuple_diskusage(self.total, used, self.free)


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> Disk:
    disk = Disk()
    monkeypatch.setattr(shutil, "disk_usage", lambda path: disk.usage(path))
    return disk


@pytest.fixture
def project(home: Path) -> Path:
    """A plain directory with 1 MB that can't be compressed, and 1 MB that can."""
    write(home / "data" / "random.bin", random_bytes(MB))
    write(home / "data" / "zeros.bin", b"\0" * MB)
    return home / "data"


def test_free_space_is_shown_after_the_backup(
    project: Path, backups: Backups, disk: Disk
) -> None:
    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert "\nFree on the Target: 50.0 GB\n" in run.out


@pytest.mark.parametrize("encrypt", [True, False])
def test_warning_if_the_archive_may_not_fit(
    encrypt: bool, project: Path, backups: Backups, disk: Disk
) -> None:
    if not encrypt:
        backups.without_encryption()
    disk.free = 900 * KB

    run = backups.run(project)

    assert run.code == 0
    assert run.archive.exists()
    [warning] = run.err.splitlines()
    assert warning.startswith(f"private-sync: warning: the Archive of {project} ")
    assert "about 1.0 MB" in warning
    assert "900.0 KB" in warning


def test_content_that_fits_uncompressed_needs_no_estimate(
    project: Path, backups: Backups, disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    sampled = []
    sample_files = contents.sample_files

    def sample(files: list[tuple[str, int]]) -> list:
        sampled.extend(files)
        return sample_files(files)

    monkeypatch.setattr(contents, "sample_files", sample)
    disk.free = 2 * MB + KB
    assert backups.run(project).err == ""
    assert sampled == []

    # Now only compression makes it fit.
    disk.free = 2 * MB
    assert backups.run(project).err == ""
    assert len(sampled) == 2


def test_estimate_that_fails_causes_no_warning(
    project: Path, backups: Backups, disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(files: list[tuple[str, int]]) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(contents, "sample_files", fail)
    disk.free = KB

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert run.archive.exists()


@pytest.mark.parametrize("stop", [Stopped, KeyboardInterrupt])
def test_estimate_can_be_stopped(
    stop: type[BaseException],
    project: Path,
    backups: Backups,
    disk: Disk,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupt(files: list[tuple[str, int]]) -> None:
        raise stop("stopped by a test")

    monkeypatch.setattr(contents, "sample_files", interrupt)
    disk.free = KB

    if stop is Stopped:
        assert "stopped by a test" in backups.fail(project)
    else:
        with pytest.raises(KeyboardInterrupt):
            backups.run(project)
    assert backups.files() == []


def test_many_files_take_space_even_if_they_are_empty(
    home: Path, backups: Backups, disk: Disk
) -> None:
    for number in range(2000):
        write(home / "many" / f"{number}.txt", "")
    disk.free = 20 * KB

    run = backups.run(home / "many")

    assert run.archive.stat().st_size > disk.free
    assert "warning" in run.err


def test_only_layers_up_to_the_cut_off_count(
    project: Path, backups: Backups, disk: Disk
) -> None:
    write(project / "small.bin", random_bytes(3 * KB))
    disk.free = 2 * KB

    small = backups.run(project, "--through", "small-private")

    assert "about 3.1 KB, and 2.0 KB are free" in small.err
    disk.free = 4 * KB
    assert backups.run(project, "--through", "small-private").err == ""
    assert "warning" in backups.run(project).err


def test_history_counts_with_its_real_size(
    home: Path, tmp_path: Path, backups: Backups, disk: Disk
) -> None:
    # As loose objects, versions of a file take much more space than in a bundle.
    repo = make_repo(home / "repo", {})
    content = random_bytes(50 * KB)
    for number in range(10):
        write(repo / "a.bin", content + bytes([number]))
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", str(number))
    before = tree_state(repo)

    disk.free = 60 * KB
    assert backups.run(repo).err == ""
    disk.free = 40 * KB
    run = backups.run(repo)
    assert (run.code, run.err.count("warning")) == (0, 1)
    assert backups.run(repo, "--through", "unsaved").err == ""
    assert tree_state(repo) == before


def test_objects_of_git_lfs_count(home: Path, backups: Backups, disk: Disk) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    store = Store(repo)
    store.commit("random.bin", random_bytes(300 * KB))
    store.commit("zeros.bin", b"\0" * 300 * KB)

    disk.free = 200 * KB
    assert "is about 30" in backups.run(repo).err
    disk.free = 400 * KB
    assert backups.run(repo).err == ""


def test_history_of_nested_repositories_counts(
    home: Path, backups: Backups, disk: Disk
) -> None:
    repo = make_repo(home / "repo", {"a.txt": "a"})
    make_repo(repo / "inner", {"random.bin": random_bytes(100 * KB)})
    disk.free = 90 * KB

    assert "warning" in backups.run(repo).err


# A Target that doesn't say how much is free.


@pytest.mark.parametrize(
    ("total", "free"), [(0, 0), (0, 5 * GB), (GB, 2 * GB), (GB, -1), (-1, -1)]
)
def test_unusable_numbers_cause_no_message(
    total: int, free: int, project: Path, backups: Backups, disk: Disk
) -> None:
    disk.total, disk.free = total, free

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert "Free on" not in run.out


def test_full_target_is_reported_as_such(
    project: Path, backups: Backups, disk: Disk
) -> None:
    disk.free = 0

    run = backups.run(project)

    assert run.code == 0
    assert "0 B are free" in run.err
    assert "Free on the Target: 0 B\n" in run.out


def test_target_that_fails_to_answer(
    project: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: Path) -> None:
        raise OSError(38, "Function not implemented")

    monkeypatch.setattr(shutil, "disk_usage", fail)

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert "Free on" not in run.out


def test_target_that_drops_out_before_the_question(
    project: Path, backups: Backups, monkeypatch: pytest.MonkeyPatch
) -> None:
    is_dir = Path.is_dir

    def fail_in_thread(path: Path, **options: bool) -> bool:
        if threading.current_thread() is not threading.main_thread():
            raise OSError(errno.EIO, "Input/output error")
        return is_dir(path, **options)

    uncaught: list[object] = []
    monkeypatch.setattr(threading, "excepthook", uncaught.append)
    monkeypatch.setattr(Path, "is_dir", fail_in_thread)

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert "Free on" not in run.out
    assert uncaught == []


@pytest.fixture
def hanging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A Target that never answers, until the test is over."""
    is_over = threading.Event()

    def hang(path: Path) -> None:
        is_over.wait(60)
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(shutil, "disk_usage", hang)
    monkeypatch.setattr(free_space, "_TIMEOUT", 0.1)
    yield
    is_over.set()


def test_target_that_does_not_answer_in_time(
    project: Path, backups: Backups, hanging: None
) -> None:
    start = time.monotonic()

    run = backups.run(project)

    assert (run.code, run.err) == (0, "")
    assert "Free on" not in run.out
    assert time.monotonic() - start < 30


# Several backups, and other outcomes.


def test_each_project_is_compared_with_the_space_free_at_that_time(
    home: Path, backups: Backups, disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        make_repo(home / "code" / name, {"random.bin": random_bytes(100 * KB)})

    def usage(path: Path) -> shutil._ntuple_diskusage:
        saved = sum(file.stat().st_size for file in backups.files())
        disk.free = max(0, 250 * KB - saved)
        return disk.usage(path)

    monkeypatch.setattr(shutil, "disk_usage", usage)

    run = backups.run(home / "code", "--multi-project")

    assert run.code == 0
    [warning] = run.err.splitlines()
    assert f"the Archive of {home / 'code' / 'c'} may not fit" in warning
    shown = [line for line in run.out.splitlines() if line.startswith("Free on")]
    assert len(shown) == len(set(shown)) == 3


def test_free_space_is_that_after_deleting_old_archives(
    project: Path, backups: Backups, disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups.configure(f'path = "{backups.target}"\nkeep = 1')
    backups.run(project)

    def usage(path: Path) -> shutil._ntuple_diskusage:
        disk.free = (10 - len(backups.files())) * GB
        return disk.usage(path)

    monkeypatch.setattr(shutil, "disk_usage", usage)

    run = backups.run(project)

    assert "Deleted older Archives" in run.out
    assert "Free on the Target: 9.0 GB" in run.out


def test_space_is_asked_for_in_the_repo_folder(
    project: Path, backups: Backups, disk: Disk
) -> None:
    # A directory can have a limit of its own.
    archive = backups.run(project).archive

    assert disk.asked == [backups.target, archive.parent]


def test_warning_does_not_hide_a_problem(
    project: Path, backups: Backups, disk: Disk
) -> None:
    write(project / "secret.txt", "x").chmod(0)
    disk.free = KB

    run = backups.run(project)

    assert run.code == 1
    assert "warning" in run.err


def test_target_that_gets_full_after_the_warning(
    project: Path, backups: Backups, disk: Disk
) -> None:
    disk.free = 500 * KB
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (500 * KB, limits[1]))
    try:
        error = backups.fail(project)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)

    warning, failure = error.splitlines()
    assert "may not fit" in warning
    assert "nothing was saved" in failure


def test_warning_that_cannot_be_printed(project: Path, backups: Backups) -> None:
    program = (
        "import shutil, sys; from private_sync.cli import main;"
        "shutil.disk_usage = lambda _: shutil._ntuple_diskusage(9**9, 9**9, 0);"
        "sys.exit(main())"
    )
    with open("/dev/full", "w") as full:
        command = [sys.executable, "-c", program, "backup", str(project), "--to", "usb"]
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=full, text=True)

    assert done.returncode == 0
    assert "Free on the Target: 0 B" in done.stdout
