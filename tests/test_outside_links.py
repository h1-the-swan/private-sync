"""What is said about symlinks that lead outside the Project."""

import json
import shutil
from pathlib import Path

import pytest
from backup_helpers import Backups
from json_helpers import run_json
from project_helpers import Preview, git, make_repo, write

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

TITLE = "Symlinks that lead outside the Project"


def link(place: Path, target: str | Path) -> Path:
    place.parent.mkdir(parents=True, exist_ok=True)
    place.symlink_to(target)
    return place


def test_preview_groups_links_by_the_place_they_lead_to(
    tmp_path: Path, preview
) -> None:
    drive = tmp_path / "drive"
    write(drive / "set" / "a.csv", 10)
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    for name in "abcde":  # Only one of them is there.
        link(repo / "data" / name, drive / "set" / f"{name}.csv")
    link(repo / "relative", "../elsewhere/notes")

    result = preview(repo)

    assert result.code == 0
    assert result.section(TITLE).splitlines() == [
        f"  {drive}/set: data/a, data/b, data/c and 2 more",
        f"  {tmp_path}/elsewhere/notes: relative",
    ]


def test_links_that_stay_in_the_project_give_no_note(tmp_path: Path, preview) -> None:
    repo = make_repo(
        tmp_path / "repo", {"a.txt": 10, "deep/er/b.txt": 10, ".gitignore": "/dist/\n"}
    )
    write(repo / "dist" / "out.js", 10)
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(linked))
    nested = make_repo(repo / "vendor" / "lib", {"c.txt": 10})
    link(repo / "relative", "deep/er/b.txt")
    link(repo / "deep" / "up", "../a.txt")
    link(repo / "roundabout", "../repo/a.txt")
    link(repo / "absolute", repo / "a.txt")
    link(repo / "slashes", f"//{repo}//deep/./er/")
    link(repo / "all", ".")
    link(repo / "chain", "relative")
    link(repo / "gone", "no/such/file")
    link(repo / "loop", "loop")
    link(repo / "ping", "pong/x")
    link(repo / "pong", "ping/x")
    link(repo / "git", ".git/config")
    link(repo / "ignored", "dist/out.js")
    link(repo / "to-nested", nested / "c.txt")
    link(nested / "to-outer", "../../a.txt")
    link(repo / "to-worktree", linked / "a.txt")
    link(linked / "to-main", repo / "a.txt")

    for options in ([], ["--no-worktrees"]):
        result = preview(repo, *options)
        assert result.code == 0
        assert TITLE not in result.out


def test_links_that_leave_through_another_link(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10, ".gitignore": "/build/\n"})
    drive = tmp_path / "drive"
    link(repo / "data", drive)
    link(repo / "first", "second")
    link(repo / "second", "data/sub/../x.csv")
    link(repo / "build" / "cache", "/var/cache/thing")
    link(repo / "through-ignored", "build/cache/x")
    # What `..` stands for depends on where a link leads.
    write(drive / "a.txt", 10)
    link(repo / "d", "deep/er")
    write(repo / "deep" / "er" / "b.txt", 10)
    link(repo / "still-inside", "d/../../a.txt")

    lines = preview(repo).section(TITLE).splitlines()

    assert lines == [
        f"  {drive}/x.csv: first, second",
        f"  {drive}: data",
        "  /var/cache/thing/x: through-ignored",
    ]


def test_links_in_every_checkout_and_nested_repository(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    linked = tmp_path / "linked"
    link(repo / "shared", "/srv/shared")  # Committed, so the history has it.
    git(repo, "add", "shared")
    git(repo, "commit", "-q", "-m", "link")
    git(repo, "worktree", "add", "-q", str(linked))
    link(linked / "own", "/srv/own/x")
    nested = make_repo(repo / "vendor" / "lib", {"c.txt": 10})
    link(nested / "far", "../../../far")
    link(repo / "node_modules" / "tool", "/opt/tool")  # Unsaved, as git sees it.
    write(repo / ".git" / "info" / "exclude", "node_modules/\n")

    lines = preview(repo).section(TITLE).splitlines()

    assert lines == [
        "  /srv/shared: shared (in 2 Checkouts)",
        "  /srv/own/x: own in worktree linked",
        f"  {tmp_path}/far: vendor/lib/far",
    ]


def test_a_place_beside_the_checkouts_of_a_bare_repository_is_outside(
    tmp_path: Path, preview
) -> None:
    """Such files are in no Checkout, so no backup has them."""
    source = make_repo(tmp_path / "source", {"a.txt": 10})
    project = tmp_path / "project"
    git(source, "clone", "-q", "--bare", str(source), str(project / ".bare"))
    write(project / ".git", "gitdir: ./.bare\n")
    write(project / "shared.env", "x")
    git(project, "worktree", "add", "-q", "main-tree", "main")
    link(project / "main-tree" / ".env", "../shared.env")
    link(project / "main-tree" / "git", "../.bare/config")

    lines = preview(project).section(TITLE).splitlines()

    assert lines == [f"  {project}/shared.env: .env in worktree main-tree"]


@pytest.mark.parametrize("way", ["named", "worktree", "relative", "several", "home"])
def test_a_project_reached_through_a_symlink(
    way: str, tmp_path: Path, preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "disk" / "code" / "repo", {"a.txt": 10})
    git(repo, "worktree", "add", "-q", str(repo.parent / "linked"))
    code = link(tmp_path / "home" / "code", "../disk/./code")
    link(repo / "inside", code / "repo" / "a.txt")
    link(repo / "to-worktree", code / "linked" / "a.txt")
    link(repo / "outside", code / "other")
    options = []
    if way == "named":
        project = code / "repo"
    elif way == "worktree":
        project = code / "linked"
    elif way == "relative":
        monkeypatch.chdir(code / "repo")
        monkeypatch.setenv("PWD", str(code / "repo"))
        project = Path(".")
    elif way == "several":
        project, options = code, ["--multi-project", "--json"]
    else:
        monkeypatch.setenv("HOME", str(code))
        project = repo

    result = preview(project, *options)

    if way == "several":
        (entry,) = json.loads(result.out)["previews"]["projects"]
        (place,) = entry["preview"]["outside_links"]["items"]
        assert place["path"] == f"{repo.parent}/other"
    else:
        lines = result.section(TITLE).splitlines()
        assert lines == [f"  {repo.parent}/other: outside"]


def test_nothing_outside_is_followed(tmp_path: Path, preview) -> None:
    """Looking there could take long, or never end."""
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    link(tmp_path / "way", repo)
    link(repo / "back", tmp_path / "way" / "a.txt")

    lines = preview(repo).section(TITLE).splitlines()

    assert lines == [f"  {tmp_path}/way/a.txt: back"]


def test_json_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    link(repo / "b", "/srv/set/1")
    link(tmp_path / "linked" / "b", "/srv/set/1")
    link(repo / "c", "/srv/set/2")
    link(repo / "d", "/opt/\udcffodd")

    def outside(*options: str) -> dict:
        result = run_json(capsys, "preview", repo, "--json", *options)
        assert result.code == 0
        return result.preview["outside_links"]

    def entry(checkout: str, path: str, leads_to: str) -> dict:
        return {"checkout": checkout, "path": path, "leads_to": leads_to}

    nothing = {"count": 0, "size": None}
    of_set = [
        entry("main", "b", "/srv/set/1"),
        entry("worktrees/linked", "b", "/srv/set/1"),
        entry("main", "c", "/srv/set/2"),
    ]
    odd = '"/opt/\\377odd"'
    assert outside() == {
        "items": [
            {"path": "/srv/set", "links": {"items": of_set, "omitted": nothing}},
            {
                "path": odd,
                "links": {"items": [entry("main", "d", odd)], "omitted": nothing},
            },
        ],
        "omitted": nothing,
    }
    assert outside("--top", "1") == {
        "items": [
            {
                "path": "/srv/set",
                "links": {"items": of_set[:1], "omitted": nothing | {"count": 2}},
            }
        ],
        "omitted": nothing | {"count": 1},
    }


def test_no_links_in_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(tmp_path / "plain" / "a.txt", 10)

    found = run_json(capsys, "preview", tmp_path / "plain", "--json")

    empty = {"items": [], "omitted": {"count": 0, "size": None}}
    assert found.preview["outside_links"] == empty


def lines_below(document: str, heading: str) -> list[str]:
    """The indented lines of a section in `NOT-INCLUDED.md`."""
    section = document.partition(f"\n## {heading}\n")[2].partition("\n## ")[0]
    return [line for line in section.splitlines() if line.startswith("    ")]


def test_a_backup_lists_the_links_it_has(tmp_path: Path, backups: Backups) -> None:
    repo = make_repo(tmp_path / "repo", {".gitignore": "/private\n/keep\n"})
    link(repo / "tracked", "/srv/set/tracked")
    git(repo, "add", "tracked")
    git(repo, "commit", "-q", "-m", "link")
    git(repo, "worktree", "add", "-q", str(tmp_path / "linked"))
    link(repo / "unsaved", "/srv/set/unsaved")
    link(repo / "private", "../elsewhere")
    link(repo / "odd\n\x1b[1mname", "/srv/odd\n# Title")

    everything = backups.run(repo)

    assert everything.code == 0
    unpacked = everything.unpack(tmp_path / "everything")
    section = Preview(0, everything.out).section(TITLE).splitlines()
    assert section == [
        "  /srv/set: tracked (in 2 Checkouts), unsaved",
        r'  "/srv/odd\n# Title": "odd\n\033[1mname"',
        f"  {tmp_path}/elsewhere: private",
    ]
    assert lines_below(unpacked.not_included, TITLE) == [
        "    /srv/set",
        "      main/tracked -> /srv/set/tracked",
        "      worktrees/linked/tracked -> /srv/set/tracked",
        "      main/unsaved -> /srv/set/unsaved",
        r'    "/srv/odd\n# Title"',
        r'      "main/odd\n\033[1mname" -> "/srv/odd\n# Title"',
        f"    {tmp_path}/elsewhere",
        f"      main/private -> {tmp_path}/elsewhere",
    ]
    assert unpacked.problems == []

    # Without the history, the Archive doesn't have the tracked one.
    unsaved = backups.run(repo, "--through", "unsaved")
    assert Preview(0, unsaved.out).section(TITLE).splitlines() == [
        r'  "/srv/odd\n# Title": "odd\n\033[1mname"',
        "  /srv/set/unsaved: unsaved",
    ]
    without_private = backups.run(repo, "--through", "history", "--no-worktrees")
    assert Preview(0, without_private.out).section(TITLE).splitlines() == [
        "  /srv/set: tracked, unsaved",
        r'  "/srv/odd\n# Title": "odd\n\033[1mname"',
    ]


def test_a_long_list_is_cut(tmp_path: Path, preview, backups: Backups) -> None:
    project = tmp_path / "project"
    for number in range(12):
        link(project / f"l{number:02}", f"/srv/{number:02}/x")
    link(project / "m", "/srv/11/x")

    shown = preview(project).section(TITLE).splitlines()

    assert shown[0] == "  /srv/11/x: l11, m"
    assert shown[1] == "  /srv/00/x: l00"
    assert len(shown) == 11
    assert shown[-1] == "  and 2 more places, with 2 symlinks"
    top = preview(project, "--top", "1").section(TITLE).splitlines()
    assert top == [shown[0], "  and 11 more places, with 11 symlinks"]
    run = backups.run(project)
    last = Preview(0, run.out).section(TITLE).splitlines()[-1]
    assert last == f"{shown[-1]}, all listed in NOT-INCLUDED.md in the Archive"
    document = run.unpack(tmp_path / "unpacked").not_included
    assert sum(" -> " in line for line in lines_below(document, TITLE)) == 13


def test_no_section_without_such_links(tmp_path: Path, backups: Backups) -> None:
    write(tmp_path / "project" / "a.txt", 10)
    link(tmp_path / "project" / "b", "a.txt")

    run = backups.run(tmp_path / "project")

    assert TITLE not in run.out
    assert TITLE not in run.unpack(tmp_path / "unpacked").not_included


def test_several_projects_count_them(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "code" / "repo", {"a.txt": 10})
    link(repo / "b", "/srv/x")

    result = preview(tmp_path / "code", "--multi-project")

    assert result.code == 0
    assert "Not shown here: 1 symlink that leads outside" in result.out
    link(repo / "c", "/opt/x")
    result = preview(tmp_path / "code", "--multi-project")
    assert "Not shown here: 2 symlinks that lead outside" in result.out


def test_places_that_belong_to_the_project_elsewhere(tmp_path: Path, preview) -> None:
    repo = make_repo(tmp_path / "repo", {"a.txt": 10})
    git(repo, "worktree", "add", "-q", str(tmp_path / "moved"))
    shutil.rmtree(tmp_path / "moved")  # Which is a problem of its own.
    link(repo / "to-missing", tmp_path / "moved" / "a.txt")
    (repo / "vendor").mkdir()
    kept = f"--separate-git-dir={tmp_path / 'kept'}"
    git(repo, "init", "-q", kept, str(repo / "vendor" / "lib"))
    link(repo / "to-git-directory", tmp_path / "kept" / "config")

    result = preview(repo)

    assert result.code == 1
    assert "missing worktree moved" in result.out
    assert TITLE not in result.out
