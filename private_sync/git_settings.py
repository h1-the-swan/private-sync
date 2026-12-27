"""Read git's config, take secrets out of it, and tell which settings are harmless.

An Archive can't show who made it, and many settings name a program that git runs. A
restored repository therefore gets only settings that are listed here, with values that
are checked as well.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from private_sync.git_names import is_remote_name
from private_sync.git_status import GitError, run_git, without_credentials

# Settings whose name says that the value is a secret. Dropping one too many is fine.
_SECRET_NAME = re.compile(
    r"extraheader|pass|token|secret|authorization|api-?key|cookie$|credential"
)
_URL = re.compile(r"[A-Za-z0-9+.-]+://")
_URL_IN_TEXT = re.compile(r"[A-Za-z0-9+.-]+://[^\s'\"]+")

_BOOL = "true|false|yes|no|on|off|0|1|"
_FALSE = "false|no|off|0|"
_TEXT = r"[^\x00-\x1f\x7f]*"
_NAME = r"(?!-)[\w./+-]+"
_REF = r"refs/[^\x00-\x20\x7f~^:?*\[\\]+"

# Git finds these out for a new repository, or they describe how it stores things.
_SET_BY_GIT = {
    "core.bare",
    "core.filemode",
    "core.ignorecase",
    "core.precomposeunicode",
    "core.repositoryformatversion",
    "core.symlinks",
    "extensions.objectformat",
    # `remote.<name>.promisor` does the same.
    "extensions.partialclone",
    "extensions.refstorage",
    "extensions.worktreeconfig",
}

# What a harmless value looks like, by the name of the setting without a subsection.
# Aliases aren't here, because `-c` in one can change any setting.
_HARMLESS = {
    "author.email": _TEXT,
    "author.name": _TEXT,
    "branch.autosetupmerge": f"{_BOOL}|always|inherit|simple",
    "branch.autosetuprebase": "never|local|remote|always",
    "commit.verbose": _BOOL,
    "committer.email": _TEXT,
    "committer.name": _TEXT,
    "core.autocrlf": f"{_BOOL}|input",
    "core.eol": "lf|crlf|native",
    # On a file system with modes or symlinks, git would otherwise see changes in files
    # that come from one without.
    "core.filemode": _FALSE,
    "core.logallrefupdates": f"{_BOOL}|always",
    "core.quotepath": _BOOL,
    "core.safecrlf": f"{_BOOL}|warn",
    "core.symlinks": _FALSE,
    "fetch.prune": _BOOL,
    "fetch.prunetags": _BOOL,
    "merge.conflictstyle": "merge|diff3|zdiff3",
    "merge.ff": f"{_BOOL}|only",
    "pull.ff": f"{_BOOL}|only",
    "pull.rebase": f"{_BOOL}|merges|m|interactive|i",
    "push.autosetupremote": _BOOL,
    "push.default": "nothing|current|upstream|tracking|simple",
    "push.followtags": _BOOL,
    "rebase.autosquash": _BOOL,
    "rebase.autostash": _BOOL,
    "rebase.updaterefs": _BOOL,
    "rerere.autoupdate": _BOOL,
    "rerere.enabled": _BOOL,
    "user.email": _TEXT,
    "user.name": _TEXT,
    "user.useconfigonly": _BOOL,
}
_SPARSE = {
    "core.sparsecheckout": _BOOL,
    "core.sparsecheckoutcone": _BOOL,
    "index.sparse": _BOOL,
}
_HARMLESS_OF_BRANCH = {
    "description": r"[^\x00]*",
    "merge": _REF,
    "rebase": f"{_BOOL}|merges|m|interactive|i",
    "vscode-merge-base": _NAME,
}
# The other settings of a remote name programs, or can make a push delete branches.
_HARMLESS_OF_REMOTE = {
    # A fetch must not overwrite local branches.
    "fetch": r"\+?refs/[^\s:]+(:refs/(remotes|tags|notes)/[^\s:]+)?",
    # The remote of a partial clone, which git asks for objects that it lacks.
    "partialclonefilter": r"[\w:=+%./-]+",
    "promisor": _BOOL,
    "prune": _BOOL,
    "prunetags": _BOOL,
    "skipdefaultupdate": _BOOL,
    "skipfetchall": _BOOL,
    "tagopt": "--tags|--no-tags",
}
# git runs an `update` setting that starts with "!".
_HARMLESS_OF_SUBMODULE = {"active": _BOOL}
_NAMES_A_REMOTE = {"checkout.defaultremote", "remote.pushdefault"}

# For any other scheme, and for `<name>::<address>`, git runs `git-remote-<name>`. That
# of `ext` runs whatever the address says.
_URL_SCHEMES = {
    "file", "ftp", "ftps", "git", "git+ssh", "http", "https", "ssh", "ssh+git"
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Setting:
    """One line of git's config. `value` is None for a name on its own, which is true.

    `key` is as git prints it, with the section and the name in lower case.
    """

    key: str
    value: str | None

    @property
    def parts(self) -> tuple[str, str | None, str]:
        """The section, the subsection if there is one, and the name."""
        section, _, rest = self.key.partition(".")
        subsection, dot, name = rest.rpartition(".")
        return section, subsection if dot else None, name


@dataclass
class SortedSettings:
    """Settings from an Archive. `others` need a look before they take effect."""

    harmless: list[Setting] = field(default_factory=list)
    others: list[Setting] = field(default_factory=list)


def read_settings(file: Path, *, isolated: bool = False) -> list[Setting]:
    """The settings in one file, without those of files it includes. Raises GitError."""
    output = run_git(
        file.parent, "config", "--file", str(file), "--no-includes", "--list", "-z",
        isolated=isolated,
    )  # fmt: skip
    settings = []
    for entry in filter(None, output.split("\0")):
        key, newline, value = entry.partition("\n")
        settings.append(Setting(key, value if newline else None))
    return settings


def write_settings(file: Path, settings: Iterable[Setting]) -> None:
    """Write settings at the end of a file. Raises GitError if git misreads them."""
    settings = list(settings)
    before = read_settings(file, isolated=True) if file.exists() else []
    lines = []
    last = None
    for setting in settings:
        section, subsection, name = setting.parts
        if (section, subsection) != last:
            last = (section, subsection)
            quoted = "" if subsection is None else f' "{_escape(subsection)}"'
            lines.append(f"[{section}{quoted}]")
        value = "" if setting.value is None else f' = "{_escape_value(setting.value)}"'
        lines.append(f"\t{name}{value}")
    with open(file, "ab") as output:
        output.write(os.fsencode("".join(f"{line}\n" for line in lines)))
    if read_settings(file, isolated=True) != before + settings:
        raise GitError("git's config has a setting that can't be written")


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _escape_value(text: str) -> str:
    return _escape(text).replace("\n", "\\n").replace("\t", "\\t").replace("\b", "\\b")


def without_secrets(settings: Iterable[Setting]) -> tuple[list[Setting], list[str]]:
    """The settings without passwords and tokens, and the names of those changed.

    A setting whose value is a secret as a whole is left out.
    """
    kept: list[Setting] = []
    changed: list[str] = []
    for setting in settings:
        section, subsection, name = setting.parts
        # An address in the name can hold a password as well.
        clean_subsection = _clean(subsection) if subsection is not None else None
        middle = "" if clean_subsection is None else f"{clean_subsection}."
        key = f"{section}.{middle}{name}"
        value = setting.value
        is_secret = value is not None and (
            _SECRET_NAME.search(name) is not None
            # A helper can be a line of shell code that prints a password.
            or (section == "credential" and value.lstrip().startswith("!"))
        )
        if value is not None and not is_secret:
            value = _clean(value)
        if is_secret or (key, value) != (setting.key, setting.value):
            changed.append(key)
        if not is_secret:
            kept.append(Setting(key, value))
    return kept, sorted(set(changed))


def _clean(text: str) -> str:
    if _URL.match(text):
        return without_credentials(text)
    return _URL_IN_TEXT.sub(lambda match: without_credentials(match.group()), text)


def without_url_credentials(content: bytes) -> bytes:
    """Any text without the passwords and tokens in its URLs."""
    text = os.fsdecode(content)
    return os.fsencode(
        _URL_IN_TEXT.sub(lambda match: without_credentials(match.group()), text)
    )


def without_secret_lines(config: bytes) -> bytes:
    """A config that git can't read, without the lines that may hold a secret."""
    lines = []
    for line in config.splitlines(keepends=True):
        name, _, value = os.fsdecode(line).partition("=")
        is_command = value.lstrip(' \t"').startswith("!")
        if not _SECRET_NAME.search(name.lower()) and not is_command:
            lines.append(without_url_credentials(line))
    return b"".join(lines)


def is_harmless_url(url: str) -> bool:
    """Whether git itself handles a URL, without a program or option in it.

    A relative path isn't harmless, because it can lead to a repository among the files
    that came with it.
    """
    if not re.fullmatch(_TEXT, url) or re.match(r"[A-Za-z0-9+.-]*::", url):
        return False
    if url.startswith("/"):
        return True
    scheme, separator, rest = url.partition("://")
    if separator and re.fullmatch(r"[A-Za-z0-9+.-]+", scheme):
        if scheme == "file":
            return rest.startswith("/")
        host = rest.partition("/")[0].rpartition("@")[2]
        return scheme in _URL_SCHEMES and _is_harmless_host(host)
    # `me@example.com:path` stands for SSH.
    host, colon, _ = url.partition("/")[0].partition(":")
    return bool(colon) and _is_harmless_host(host.rpartition("@")[2])


def _is_harmless_host(host: str) -> bool:
    return host != "" and not host.startswith("-")


def sort_settings(settings: Iterable[Setting]) -> SortedSettings:
    """Separate the settings of a repository that can be used without a look at them.

    A setting that git finds out by itself for a new repository is in neither group. All
    settings of a remote are kept together.
    """
    settings = list(settings)
    remotes = _harmless_remotes(settings)
    result = SortedSettings()
    for setting in settings:
        if _is_harmless(setting, remotes):
            result.harmless.append(setting)
        elif setting.key not in _SET_BY_GIT:
            result.others.append(setting)
    return result


def has_only_harmless(settings: Iterable[Setting]) -> bool:
    """Whether a config can be used as a whole, as it is in its file."""
    settings = list(settings)
    # git acts on these, although a restore never copies them.
    names = {"extensions.partialclone", "extensions.worktreeconfig"}
    return not sort_settings(settings).others and names.isdisjoint(
        setting.key for setting in settings
    )


def _harmless_remotes(settings: Iterable[Setting]) -> set[str]:
    """The names of the remotes that git may use.

    git takes the name itself for the address of a remote without a `url`.
    """
    harmless: set[str] = set()
    others: set[str] = set()
    for setting in settings:
        section, remote, name = setting.parts
        if section != "remote" or remote is None or not name.endswith("url"):
            continue
        url = setting.value
        if url is None or not is_harmless_url(url) or not is_remote_name(remote):
            others.add(remote)
        elif name == "url":
            harmless.add(remote)
    return harmless - others


def sort_worktree_settings(settings: Iterable[Setting]) -> SortedSettings:
    """The same for the config of a single Checkout, where only the settings of a sparse
    checkout count as harmless."""
    result = SortedSettings()
    for setting in settings:
        if _matches(_SPARSE.get(setting.key), setting.value):
            result.harmless.append(setting)
        elif setting.key not in _SET_BY_GIT:
            result.others.append(setting)
    return result


def _is_harmless(setting: Setting, remotes: set[str]) -> bool:
    section, subsection, name = setting.parts
    value = setting.value
    if setting.key in _NAMES_A_REMOTE:
        return value in remotes
    if subsection is None:
        return _matches((_HARMLESS | _SPARSE).get(setting.key), value)
    if section == "branch":
        if name in ("remote", "pushremote"):
            return value == "." or value in remotes
        return _matches(_HARMLESS_OF_BRANCH.get(name), value)
    if section == "remote" and subsection in remotes:
        if name in ("url", "pushurl"):
            return True  # `remotes` has only those where all of them are harmless.
        return _matches(_HARMLESS_OF_REMOTE.get(name), value)
    if section == "submodule":
        if name == "url":
            return value is not None and is_harmless_url(value)
        return _matches(_HARMLESS_OF_SUBMODULE.get(name), value)
    return False


def _matches(pattern: str | None, value: str | None) -> bool:
    if pattern is None:
        return False
    if value is None:
        return "true" in pattern.split("|")
    # git takes these words in any case.
    flags = re.IGNORECASE if pattern.startswith((_BOOL, _FALSE)) else 0
    return re.fullmatch(pattern, value, flags) is not None


def may_name_programs(attributes: bytes) -> bool:
    """Whether attributes choose a filter, diff or merge driver by name.

    Such a driver is a program from the config, which may be that of the user.
    """
    return re.search(rb"(^|\s)(filter|diff|merge)=", attributes) is not None
