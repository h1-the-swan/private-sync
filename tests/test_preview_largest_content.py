"""What `preview` lists as the largest content of each Layer, whatever its size."""

import shutil
from pathlib import Path

import pytest
from json_helpers import run_json
from project_helpers import Preview, git, make_repo, write

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

KB = 1024


def largest(result: Preview) -> dict[str, list[str]]:
    """The lines listed for each Layer, by its name."""
    found: dict[str, list[str]] = {}
    lines: list[str] = []
    for line in result.section("Largest content").splitlines():
        if line.startswith("    "):
            lines.append(line.strip())
        else:
            lines = found[line.strip().removesuffix(":")] = []
    return found


def test_small_project_has_the_largest_content_of_each_layer(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "/private/\n/data/\n", "a": 1})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    write(repo / "notes" / "one.txt", 3 * KB)
    write(repo / "notes" / "two.txt", 3 * KB)
    write(repo / "draft.txt", KB)
    write(repo / "private" / "key", 10)
    write(repo / "data" / "results.bin", b"\0" * 20 * KB)
    write(linked / "data" / "other.bin", b"\0" * 30 * KB)

    result = preview(repo)

    assert result.section("Large content") == ""
    assert largest(result) == {
        "unsaved": ["notes/: 6.0 KB in 2 files", "draft.txt: 1.0 KB"],
        "small-private": ["private/key: 10 B"],
        "everything-else": ["data/results.bin: 20.0 KB"],
        "extras": ["data/other.bin: 30.0 KB"],
    }


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A plain directory with small text files, whose names say their size in KB."""
    for name in (
        "a/x1",
        "a/y1",
        "a/z1",
        "5",
        "4",
        "b/c/d/7",
        "b/c/d/8",
        "b/c/3",
        "b/6",
    ):
        write(tmp_path / "plain" / name, int(name[-1]) * KB)
    return tmp_path / "plain"


def test_top_sets_the_length_of_the_list_and_the_rest_is_counted(
    project: Path, preview
) -> None:
    (by_default,) = largest(preview(project)).values()
    (longer,) = largest(preview(project, "--top", "5")).values()
    (all_of_it,) = largest(preview(project, "--top", "6")).values()
    (nothing,) = largest(preview(project, "--top", "0")).values()

    in_order = [
        "b/c/d/: 15.0 KB in 2 files",
        "b/6: 6.0 KB",
        "5: 5.0 KB",
        "4: 4.0 KB",
        "a/: 3.0 KB in 3 files",
        "b/c/3: 3.0 KB",
    ]
    assert by_default == [
        *in_order[:3],
        "and 3 more files or directories, 10.0 KB in all",
    ]
    assert longer == [*in_order[:5], "and 1 more file or directory, 3.0 KB in all"]
    assert all_of_it == in_order
    assert nothing == ["and 6 more files or directories, 36.0 KB in all"]


def test_only_the_content_in_the_layer_itself_is_counted(
    tmp_path: Path, preview
) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "*.env\n", "app/main.py": KB})
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    for checkout in (repo, linked):
        write(checkout / "app" / "main.py", 2 * KB)
        write(checkout / "app" / "new.py", 2 * KB)
        write(checkout / "app" / "local.env", 10)
    # A file here and a directory there.
    write(repo / "notes", 100)
    write(linked / "notes" / "a", 30)
    write(linked / "notes" / "b", 30)

    assert largest(preview(repo)) == {
        "unsaved": [
            "app/ (in 2 Checkouts): 8.0 KB in 4 files",
            "notes: 100 B",
            "notes/: 60 B in 2 files",
        ],
        "small-private": ["app/local.env (in 2 Checkouts): 20 B in 2 files"],
    }


def test_layer_with_only_empty_files_is_listed(tmp_path: Path, preview) -> None:
    write(tmp_path / "plain" / "a" / "empty", 0)
    write(tmp_path / "plain" / "b", 0)

    (lines,) = largest(preview(tmp_path / "plain")).values()

    assert lines == ["a/: 0 B", "b: 0 B"]


def test_project_without_files_to_copy_has_no_list(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"same": 1})

    assert "Largest content" not in preview(repo).out


def test_json_has_the_same_list(
    project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(path: Path, *options: str) -> list[dict]:
        result = run_json(capsys, "preview", path, "--json", *options)
        return result.preview["largest_by_layer"]

    (of_layer,) = run(project)
    assert of_layer == {
        "layer": "small-private",
        "items": [
            {
                "path": "b/c/d/",
                "files": 2,
                "size": 15 * KB,
                "checkouts": {
                    "items": ["main"],
                    "omitted": {"count": 0, "size": None},
                },
            },
            *of_layer["items"][1:],
        ],
        "omitted": {"count": 3, "size": 10 * KB},
    }
    assert [item["path"] for item in of_layer["items"]] == ["b/c/d/", "b/6", "5"]
    (cut,) = run(project, "--top", "1")
    assert len(cut["items"]) == 1
    assert cut["omitted"] == {"count": 5, "size": 21 * KB}
    assert run(make_repo(tmp_path / "repo", {"same": 1})) == []


def test_json_top_is_the_default_length_of_the_other_lists(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_json(capsys, "preview", project, "--json").preview["top"] == 10
