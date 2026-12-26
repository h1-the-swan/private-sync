import io
import os
import random
import shutil
import tarfile
from pathlib import Path

import pytest
from project_helpers import (
    git,
    make_repo,
    parse_size,
    random_bytes,
    tree_state,
    write,
    write_sparse,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024
MB = 1024 * KB


def archive_sizes(preview) -> dict[str, float]:
    """The estimated Archive size at each Cut-off, in bytes."""
    names = ("unsaved", "history", "small-private", "everything-else", "extras")
    return {name: parse_size(preview.rows[name][3]) for name in names}


def prose(size: int, seed: int = 0) -> bytes:
    """Text that compresses about as well as real text does."""
    choose = random.Random(seed)
    words = [
        "".join(choose.choices("etaoinshrdlucmfw", k=choose.randint(2, 9)))
        for _ in range(3000)
    ]
    text = " ".join(choose.choices(words, k=size // 5))
    return text.encode()[:size]


def test_estimate_is_close_to_a_real_archive(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    # The extensions say nothing about the content.
    write(project / "text.zip", prose(6 * MB))
    write(project / "random.txt", random_bytes(3 * MB))
    write(project / "half.db", random_bytes(4 * MB) + prose(4 * MB, seed=1))
    write_sparse(project / "zeros.bin", 20)
    for number in range(20):
        write(project / "notes" / f"{number}.md", prose(30 * KB, seed=number))
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        tar.add(project)

    estimate = archive_sizes(preview(project))["extras"]

    assert estimate == pytest.approx(len(archive.getvalue()), rel=0.08)


def test_estimate_grows_with_each_cut_off(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.bin\n", "a.txt": 1})
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    write(repo / "new.dat", random_bytes(100 * KB))
    write(repo / "small.bin", random_bytes(10 * KB))
    write(repo / "large.bin", random_bytes(200 * KB))
    write(tmp_path / "linked" / "large.bin", random_bytes(400 * KB))

    sizes = archive_sizes(preview(repo))

    assert sizes["unsaved"] == pytest.approx(100 * KB, rel=0.02)
    # git's objects are compressed already.
    assert 100 * KB < sizes["history"] < 102 * KB
    assert sizes["small-private"] == pytest.approx(110 * KB, rel=0.03)
    assert sizes["everything-else"] == pytest.approx(310 * KB, rel=0.03)
    assert sizes["extras"] == pytest.approx(710 * KB, rel=0.03)


def test_estimate_does_not_depend_on_times_or_on_the_run(
    tmp_path: Path, preview
) -> None:
    project = tmp_path / "plain"
    for number in range(30):
        write(project / f"{number}.txt", prose(300 * KB, seed=number))
    before = preview(project)
    for path in project.iterdir():
        os.utime(path, (1, 1))

    assert preview(project).out == before.out


def test_links_and_empty_files_take_no_space_in_the_estimate(
    tmp_path: Path, preview
) -> None:
    outside = write(tmp_path / "outside", random_bytes(MB))
    project = tmp_path / "plain"
    write(project / "empty", b"")
    (project / "link").symlink_to(outside)
    (project / "broken").symlink_to("nowhere")

    assert archive_sizes(preview(project))["extras"] == 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_file_counts_in_full(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / "closed.txt", 20 * KB).chmod(0)

    result = preview(project)

    assert result.code == 1
    assert archive_sizes(result)["extras"] == 20 * KB


def test_source_is_unchanged(tmp_path: Path, preview) -> None:
    project = tmp_path / "plain"
    write(project / "a.bin", random_bytes(MB))
    before = tree_state(project)

    preview(project)

    assert tree_state(project) == before
