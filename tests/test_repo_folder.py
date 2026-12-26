from pathlib import Path

import pytest

from private_sync import repo_folder
from private_sync.discovery import discover_repos
from private_sync.repo_folder import check_machine, default_machine


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(repo_folder.socket, "gethostname", lambda: "laptop.lan")
    return home


def test_repo_under_home_uses_home_relative_path(home: Path, tmp_path: Path) -> None:
    repo = home / "code" / "acme" / "api"
    repo.mkdir(parents=True)

    folder = repo_folder.repo_folder(tmp_path / "t", repo, "laptop")

    assert folder == tmp_path / "t" / "laptop" / "code" / "acme" / "api"


def test_repo_outside_home_goes_under_root_marker(home: Path, tmp_path: Path) -> None:
    repo = tmp_path / "data" / "project"
    repo.mkdir(parents=True)

    folder = repo_folder.repo_folder(tmp_path / "t", repo, "laptop")

    assert folder == tmp_path / "t" / "laptop" / "_root" / repo.relative_to("/")


def test_symlinks_are_resolved_on_repo_and_home(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = home / "code" / "api"
    repo.mkdir(parents=True)
    (tmp_path / "home-link").symlink_to(home, target_is_directory=True)
    (tmp_path / "repo-link").symlink_to(repo, target_is_directory=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home-link"))

    folder = repo_folder.repo_folder(tmp_path / "t", tmp_path / "repo-link", "m")

    assert folder == tmp_path / "t" / "m" / "code" / "api"


def test_same_basename_in_different_parents_gets_different_folders(
    home: Path, tmp_path: Path
) -> None:
    first = home / "work" / "api"
    second = home / "play" / "api"
    first.mkdir(parents=True)
    second.mkdir(parents=True)

    folders = {
        repo_folder.repo_folder(tmp_path / "t", repo, "m") for repo in (first, second)
    }

    assert len(folders) == 2


def test_home_directory_itself_is_rejected(home: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="home directory"):
        repo_folder.repo_folder(tmp_path / "t", home, "m")


@pytest.mark.parametrize("marker", ["_root", "_ROOT", "_Root"])
def test_repo_under_home_root_marker_is_rejected(
    home: Path, tmp_path: Path, marker: str
) -> None:
    repo = home / marker / "tmp" / "x"
    repo.mkdir(parents=True)

    with pytest.raises(ValueError, match="_root"):
        repo_folder.repo_folder(tmp_path / "t", repo, "m")


def test_home_at_filesystem_root_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", "/")

    with pytest.raises(ValueError, match="filesystem root"):
        repo_folder.repo_folder(tmp_path / "t", tmp_path, "m")


def test_default_machine_is_short_hostname(home: Path) -> None:
    assert default_machine() == "laptop"


def test_default_machine_keeps_ip_address_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(repo_folder.socket, "gethostname", lambda: "10.0.0.5")

    assert default_machine() == "10.0.0.5"


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/", " ", " laptop", "laptop "])
def test_invalid_machine_names_are_rejected(name: str) -> None:
    with pytest.raises(ValueError, match="Machine name"):
        check_machine(name)


def test_discovered_repo_gets_the_same_folder_as_when_named_directly(
    home: Path, tmp_path: Path
) -> None:
    repo = home / "code" / "group" / "api"
    (repo / ".git").mkdir(parents=True)

    [found] = discover_repos(home / "code").repos

    expected = tmp_path / "t" / "laptop" / "code" / "group" / "api"
    assert repo_folder.repo_folder(tmp_path / "t", repo, "laptop") == expected
    assert repo_folder.repo_folder(tmp_path / "t", found, "laptop") == expected
