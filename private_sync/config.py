"""Read the user's config file, which has the Targets, the public key, and settings for
single Projects."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.encryption import (
    EncryptionError,
    check_public_key,
    holds_private_key,
    without_keys,
)
from private_sync.paths import display_path
from private_sync.user_directories import config_file

_SETTINGS = {"public_key": str, "targets": dict, "projects": dict}
_TARGET_SETTINGS = {"path": str, "public_key": str, "encrypt": bool, "keep": int}
_PROJECT_SETTINGS = {"only_unpushed_commits": bool}
_TYPE_NAMES = {
    str: "text in quotes",
    bool: "true or false",
    int: "a whole number from 1 up",
    dict: "a table",
}


class ConfigError(Exception):
    """The config can't be used. The message never holds a key."""


@dataclass(frozen=True)
class Target:
    """A place for Archives. `public_key` is None if they aren't to be encrypted.

    `keep` is how many Archives of one kind to leave there, or None for all of them.
    """

    name: str
    path: Path
    public_key: str | None = field(repr=False)
    keep: int | None = None


@dataclass(frozen=True)
class ProjectSettings:
    """What the user has set for one Project.

    With `only_unpushed`, an Archive has only the commits that are on no remote.
    """

    only_unpushed: bool = False


def load_project_settings(root: Path) -> ProjectSettings:
    """The settings for the Project at `root`, a resolved path.

    They come only from the user's config, because the files of a Project may be made by
    others. Raises ConfigError if there is a config that can't be used.
    """
    if not config_file().exists():
        return ProjectSettings()
    settings = [
        settings
        for name, settings in _read().get("projects", {}).items()
        if Path(os.path.realpath(os.path.expanduser(name))) == root
    ]
    only_unpushed = any(item.get("only_unpushed_commits") for item in settings)
    return ProjectSettings(only_unpushed)


def project_settings_lines(root: Path) -> str | None:
    """The lines for the config that turn on `only_unpushed_commits` for a Project, or
    None if its path can't be written there."""
    path = str(root)
    home = os.path.expanduser("~")
    if path.startswith(f"{home}/"):
        path = "~" + path[len(home) :]
    if not path.isprintable():
        return None
    quoted = path.replace("\\", "\\\\").replace('"', '\\"')
    return f'[projects."{quoted}"]\nonly_unpushed_commits = true'


def load_target(name: str) -> Target:
    """Read the config, all of which must be valid, and return one of its Targets.

    Raises ConfigError.
    """
    config = _read()
    targets = config.get("targets", {})
    if name not in targets:
        known = ", ".join(map(display_path, targets)) or "none"
        raise ConfigError(
            f"there is no Target {name!r} in {config_file()}. It has: {known}"
        )
    settings = targets[name]
    public_key = settings.get("public_key", config.get("public_key"))
    if not settings.get("encrypt", True):
        public_key = None
    elif public_key is None:
        raise ConfigError(
            f"{config_file()} has no `public_key` to encrypt Archives with. Create a "
            "key pair with `private-sync keygen --output FILE`, which prints the line "
            "to add. For unencrypted Archives, set `encrypt = false` for the Target"
        )
    path = Path(os.path.expanduser(settings["path"]))
    return Target(name, path, public_key, settings.get("keep"))


def _read() -> dict:
    path = config_file()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(
            f"there is no config file. Create {path} with a Target:\n\n"
            '  [targets.usb]\n  path = "/mnt/usb/backups"\n\n'
            "and above it the line that `private-sync keygen --output FILE` prints"
        ) from exc
    except OSError as exc:
        raise ConfigError(f"can't read {path}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"can't read {path}: it isn't UTF-8 text") from exc
    if holds_private_key(text):
        raise ConfigError(
            f"{path} holds a private key. Remove it: only the public key belongs "
            "there, and the private key should be kept away from this computer"
        )
    try:
        config = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"can't read {path}: {without_keys(str(exc))}") from exc
    errors = _errors(config)
    if errors:
        lines = "\n  ".join(errors)
        raise ConfigError(without_keys(f"can't use {path}:\n  {lines}"))
    return config


def _errors(config: dict) -> list[str]:
    errors = _setting_errors(config, _SETTINGS, "")
    projects = config.get("projects", {})
    for name, settings in projects.items() if isinstance(projects, dict) else ():
        where = f"projects.{display_path(name)}"
        if not isinstance(settings, dict):
            errors.append(f"{where} must be a table")
            continue
        errors += _setting_errors(settings, _PROJECT_SETTINGS, f"{where}.")
        if not os.path.isabs(os.path.expanduser(name)):
            errors.append(f"{where}: the path of a Project must start with / or ~")
    targets = config.get("targets", {})
    if not isinstance(targets, dict):
        return errors
    for name, settings in targets.items():
        where = f"targets.{display_path(name)}"
        if not isinstance(settings, dict):
            errors.append(f"{where} must be a table with a `path`")
            continue
        errors += _setting_errors(settings, _TARGET_SETTINGS, f"{where}.")
        target_path = settings.get("path")
        if target_path is None:
            errors.append(f"{where} has no `path`")
        elif isinstance(target_path, str):
            if not os.path.isabs(os.path.expanduser(target_path)):
                errors.append(f"{where}.path must start with / or ~")
        if settings.get("encrypt") is False and "public_key" in settings:
            errors.append(f"{where} has a `public_key`, but `encrypt` is false")
    return errors


def _setting_errors(settings: dict, known: dict[str, type], prefix: str) -> list[str]:
    errors = []
    for name, value in settings.items():
        where = f"{prefix}{display_path(name)}"
        if name not in known:
            errors.append(f"unknown setting: {where}")
        elif type(value) is not known[name] or (name == "keep" and value < 1):
            errors.append(f"{where} must be {_TYPE_NAMES[known[name]]}")
        elif name == "public_key":
            try:
                check_public_key(value)
            except EncryptionError as exc:
                errors.append(f"{where}: {exc}")
    return errors
