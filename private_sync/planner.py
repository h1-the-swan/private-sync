from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path
from typing import Literal

from private_sync.compression_estimate import estimate_compressed_bytes
from private_sync.defaults import (
    DEFAULT_IGNORE_DIR_PATTERNS,
    DEFAULT_IGNORE_FILE_PATTERNS,
    DEFAULT_IGNORE_FILENAME,
)
from private_sync.git_status import find_uncommitted_content

BYTES_PER_MB = 1024 * 1024
DEFAULT_MAX_TOTAL_MB = 50
DEFAULT_PER_FILE_RATIO = 0.10
SUMMARY_JSON_SCHEMA_VERSION = "2.0"
METADATA_DIR_NAME = ".private-sync"
_OVERSIZED_TOP_FILES = 20
_OVERSIZED_TOP_DIRS = 10

logger = logging.getLogger(__name__)


ExclusionCategory = Literal["ignored", "oversized", "trimmed"]
PathType = Literal["file", "directory"]
ContentKind = Literal["uncommitted", "committed"]


@dataclass(frozen=True)
class Exclusion:
    """A path the Sync Plan leaves out.

    Ignored entries carry the rule source and matched pattern, and have no size
    because Ignored paths are never measured. Oversized and Trimmed entries record
    whether the file is Uncommitted or Committed Content.
    """

    path: str
    category: ExclusionCategory
    path_type: PathType
    size_bytes: int | None
    reason: str
    rule_source: str | None = None
    pattern: str | None = None
    content: ContentKind | None = None


@dataclass(frozen=True)
class PathSize:
    path: str
    size_bytes: int


@dataclass(frozen=True)
class Thresholds:
    max_total_bytes: int
    max_file_bytes: int


@dataclass
class SyncPlan:
    repo_path: Path
    thresholds: Thresholds
    total_scanned_bytes: int
    included_bytes: int
    ignore_source: str = "defaults"
    ignore_file_name: str = DEFAULT_IGNORE_FILENAME
    ignore_dir_patterns: list[str] = field(default_factory=list)
    ignore_file_patterns: list[str] = field(default_factory=list)
    exclusions: list[Exclusion] = field(default_factory=list)
    largest_files: list[PathSize] = field(default_factory=list)
    largest_directories: list[PathSize] = field(default_factory=list)
    estimated_compressed_bytes: int | None = None
    git_warning: str | None = None

    @property
    def over_budget(self) -> bool:
        return self.total_scanned_bytes > self.thresholds.max_total_bytes

    def exclusions_in(self, category: ExclusionCategory) -> list[Exclusion]:
        return [item for item in self.exclusions if item.category == category]


def mb_to_bytes(value_mb: float) -> int:
    return int(value_mb * BYTES_PER_MB)


def is_repo(path: Path) -> bool:
    return path.is_dir() and (path / ".git").exists()


def discover_repos(source: Path) -> list[Path]:
    """Find Repos under a Repos Root, stopping at the first `.git` on each path.

    A directory containing `.git` is a Repo and is not searched further, so Repos
    nested inside it are left to that Repo's own sync. Directories matching
    DEFAULT_IGNORE_DIR_PATTERNS are not searched either, which skips vendored repos
    under `node_modules` and the like. A child is checked for `.git` before the
    patterns are applied, so a Repo named e.g. `build` is still found.
    """
    if is_repo(source):
        raise ValueError(
            f"Repos Root is itself a git repository: {source}. "
            "Run without --multi-repo to sync it as a single Repo."
        )

    def warn_unreadable(error: OSError) -> None:
        logger.warning(f"Skipping unreadable directory during discovery: {error}")

    repos: list[Path] = []
    for dirpath, dirnames, _filenames in os.walk(source, onerror=warn_unreadable):
        descend: list[str] = []
        for name in dirnames:
            child = Path(dirpath) / name
            if is_repo(child):
                repos.append(child)
            elif _matches_pattern(name, name, DEFAULT_IGNORE_DIR_PATTERNS) is None:
                descend.append(name)
        dirnames[:] = descend

    # A symlink to a Repo would otherwise sync the same Repo twice.
    unique: dict[Path, Path] = {}
    for repo in sorted(repos):
        unique.setdefault(repo.resolve(), repo)
    return sorted(unique.values())


def _iter_file_sizes(repo_path: Path) -> Iterable[tuple[Path, int]]:
    for file_path in repo_path.rglob("*"):
        if not file_path.is_file():
            continue
        if ".git" in file_path.parts:
            continue
        try:
            size = file_path.stat().st_size
        except OSError:
            continue
        yield file_path, size


def _compute_directory_sizes(repo_path: Path) -> dict[Path, int]:
    sizes: dict[Path, int] = {repo_path: 0}
    for file_path, size in _iter_file_sizes(repo_path):
        sizes[repo_path] += size
        relative_parts = file_path.relative_to(repo_path).parts[:-1]
        current = repo_path
        for part in relative_parts:
            current = current / part
            sizes[current] = sizes.get(current, 0) + size
    return sizes


@dataclass(frozen=True)
class IgnoreRules:
    source: str
    ignore_file_name: str
    dir_patterns: tuple[str, ...]
    file_patterns: tuple[str, ...]


def _load_ignore_rules(repo_path: Path) -> IgnoreRules:
    ignore_file = repo_path / DEFAULT_IGNORE_FILENAME
    if not ignore_file.exists():
        return IgnoreRules(
            source="defaults",
            ignore_file_name=DEFAULT_IGNORE_FILENAME,
            dir_patterns=DEFAULT_IGNORE_DIR_PATTERNS,
            file_patterns=DEFAULT_IGNORE_FILE_PATTERNS,
        )

    dir_patterns: list[str] = []
    file_patterns: list[str] = []

    for raw_line in ignore_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("dir:"):
            dir_patterns.append(line.removeprefix("dir:").strip())
            continue
        if line.startswith("file:"):
            file_patterns.append(line.removeprefix("file:").strip())
            continue
        if line.endswith("/"):
            dir_patterns.append(line.rstrip("/"))
            continue

        dir_patterns.append(line)
        file_patterns.append(line)

    logger.debug(f"Loaded custom ignore rules from {ignore_file}")
    return IgnoreRules(
        source=f"{DEFAULT_IGNORE_FILENAME}",
        ignore_file_name=DEFAULT_IGNORE_FILENAME,
        dir_patterns=tuple(dir_patterns),
        file_patterns=tuple(file_patterns),
    )


def _matches_pattern(name: str, rel_path: str, patterns: Iterable[str]) -> str | None:
    for pattern in patterns:
        normalized = pattern.rstrip("/")
        if fnmatch(name, normalized) or fnmatch(rel_path, normalized):
            return pattern
    return None


def _collect_scan_data(
    repo_path: Path, ignore_rules: IgnoreRules
) -> tuple[list[tuple[Path, int]], dict[Path, int], list[Exclusion]]:
    files: list[tuple[Path, int]] = []
    dir_sizes: dict[Path, int] = {repo_path: 0}
    ignored: list[Exclusion] = []

    for root, dir_names, file_names in os.walk(repo_path, topdown=True):
        root_path = Path(root)
        rel_root = root_path.relative_to(repo_path)
        if rel_root == Path("."):
            # Versions before the Summary moved to the Target left a .private-sync/
            # in the source Repo. rsync always excludes it, so it isn't scanned.
            dir_names[:] = [name for name in dir_names if name != METADATA_DIR_NAME]
            file_names = [name for name in file_names if name != METADATA_DIR_NAME]

        kept_dirs: list[str] = []
        for directory_name in dir_names:
            rel_dir = (rel_root / directory_name).as_posix()
            matched = _matches_pattern(
                name=directory_name,
                rel_path=rel_dir,
                patterns=ignore_rules.dir_patterns,
            )
            if matched is not None:
                ignored.append(
                    Exclusion(
                        path=rel_dir,
                        category="ignored",
                        path_type="directory",
                        size_bytes=None,
                        reason=(
                            f"ignored by {ignore_rules.source} directory pattern "
                            f"{matched!r}"
                        ),
                        rule_source=ignore_rules.source,
                        pattern=matched,
                    )
                )
            elif rel_dir != ".git":
                # rsync always excludes the Repo's own .git, so a custom ignore file
                # that omits it must not let it use up the Size Budget.
                kept_dirs.append(directory_name)
        dir_names[:] = kept_dirs

        for file_name in file_names:
            rel_file = (rel_root / file_name).as_posix()
            matched = _matches_pattern(
                name=file_name,
                rel_path=rel_file,
                patterns=ignore_rules.file_patterns,
            )
            if matched is not None:
                ignored.append(
                    Exclusion(
                        path=rel_file,
                        category="ignored",
                        path_type="file",
                        size_bytes=None,
                        reason=(
                            f"ignored by {ignore_rules.source} file pattern "
                            f"{matched!r}"
                        ),
                        rule_source=ignore_rules.source,
                        pattern=matched,
                    )
                )
                continue
            if rel_file == ".git":
                continue  # A worktree's gitlink file, which rsync always excludes.

            file_path = root_path / file_name
            try:
                size = file_path.stat().st_size
            except OSError:
                continue

            files.append((file_path, size))
            dir_sizes[repo_path] += size

            current = repo_path
            for part in file_path.relative_to(repo_path).parts[:-1]:
                current = current / part
                dir_sizes[current] = dir_sizes.get(current, 0) + size

    return files, dir_sizes, ignored


def _default_thresholds(max_total_bytes: int, max_file_bytes: int | None) -> Thresholds:
    if max_file_bytes is not None:
        file_limit = max_file_bytes
    else:
        file_limit = max(int(max_total_bytes * DEFAULT_PER_FILE_RATIO), mb_to_bytes(5))
    return Thresholds(max_total_bytes=max_total_bytes, max_file_bytes=file_limit)


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _format_size(value: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    current = float(value)
    for unit in units:
        if current < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(current)}{unit}"
            return f"{current:.1f}{unit}"
        current /= 1024
    return f"{value}B"


def build_sync_plan(
    repo_path: Path,
    max_total_mb: float = DEFAULT_MAX_TOTAL_MB,
    max_file_mb: float | None = None,
    bypass_size_exclusions: bool = False,
) -> SyncPlan:
    repo_path = repo_path.resolve()
    ignore_rules = _load_ignore_rules(repo_path)
    explicit_file_limit = max_file_mb is not None
    logger.debug(
        f"Using ignore rules source={ignore_rules.source} "
        f"dir_patterns={len(ignore_rules.dir_patterns)} "
        f"file_patterns={len(ignore_rules.file_patterns)}"
    )

    max_total_bytes = mb_to_bytes(max_total_mb)
    max_file_bytes = mb_to_bytes(max_file_mb) if max_file_mb is not None else None
    thresholds = _default_thresholds(max_total_bytes, max_file_bytes)

    all_files, dir_sizes, ignored_exclusions = _collect_scan_data(
        repo_path, ignore_rules
    )
    total_scanned_bytes = sum(size for _, size in all_files)

    if bypass_size_exclusions:
        largest_files: list[PathSize] = []
        largest_directories: list[PathSize] = []
        over_budget = total_scanned_bytes > thresholds.max_total_bytes
        if over_budget:
            largest_files = [
                PathSize(path=_rel(file_path, repo_path), size_bytes=size)
                for file_path, size in sorted(
                    all_files, key=lambda item: item[1], reverse=True
                )[:_OVERSIZED_TOP_FILES]
            ]
            # Every directory below the Repo root competes, so a large parent such
            # as data/ shows up even when its size is spread over many subfolders.
            # A directory whose size all sits in one child directory adds nothing,
            # and would let one deep path fill the whole list.
            passthrough = {
                path.parent
                for path in dir_sizes
                if path != repo_path and dir_sizes[path] == dir_sizes[path.parent]
            }
            directories = [
                path
                for path in dir_sizes
                if path != repo_path and path not in passthrough
            ]
            largest_directories = [
                PathSize(
                    path=_rel(directory, repo_path), size_bytes=dir_sizes[directory]
                )
                for directory in sorted(
                    directories,
                    key=lambda item: (-dir_sizes[item], _rel(item, repo_path)),
                )[:_OVERSIZED_TOP_DIRS]
            ]

        estimated_compressed_bytes = (
            estimate_compressed_bytes(all_files) if over_budget else None
        )

        logger.info(
            f"Built All-or-Nothing Mode plan for {repo_path}: "
            f"scanned={total_scanned_bytes} over_budget={over_budget}"
        )
        return SyncPlan(
            repo_path=repo_path,
            thresholds=thresholds,
            total_scanned_bytes=total_scanned_bytes,
            included_bytes=total_scanned_bytes,
            ignore_source=ignore_rules.source,
            ignore_file_name=ignore_rules.ignore_file_name,
            ignore_dir_patterns=list(ignore_rules.dir_patterns),
            ignore_file_patterns=list(ignore_rules.file_patterns),
            exclusions=sorted(ignored_exclusions, key=lambda item: item.path),
            largest_files=largest_files,
            largest_directories=largest_directories,
            estimated_compressed_bytes=estimated_compressed_bytes,
        )

    # Oversized: files over the per-file limit, whether Hard (set by the user) or Soft
    # (derived from the Size Budget).
    limit_name = "Hard Limit" if explicit_file_limit else "Soft Limit"
    oversized: list[tuple[Path, int]] = []
    kept: list[tuple[Path, int]] = []
    for file_path, size in all_files:
        if size > thresholds.max_file_bytes:
            oversized.append((file_path, size))
        else:
            kept.append((file_path, size))

    uncommitted = find_uncommitted_content(repo_path)

    def content_of(file_path: Path) -> ContentKind:
        if uncommitted.contains(_rel(file_path, repo_path)):
            return "uncommitted"
        return "committed"

    # Trimmed: drop the largest remaining Committed Content, then the largest remaining
    # Uncommitted Content, until the total fits the Size Budget. Ties are broken by
    # path so the plan is deterministic.
    kept.sort(
        key=lambda item: (
            content_of(item[0]) == "uncommitted",
            -item[1],
            _rel(item[0], repo_path),
        )
    )
    included_bytes = sum(size for _, size in kept)
    trimmed: list[tuple[Path, int]] = []
    while kept and included_bytes > thresholds.max_total_bytes:
        file_path, size = kept.pop(0)
        trimmed.append((file_path, size))
        included_bytes -= size

    # A Soft Limit is only a starting point: recover Oversized Uncommitted Content,
    # then Oversized Committed Content, smallest first while each one still fits the
    # leftover budget. Within a group, the first file that doesn't fit ends it, since
    # the rest are larger. Hard Limits never recover.
    if not explicit_file_limit:
        oversized.sort(
            key=lambda item: (
                content_of(item[0]) == "committed",
                item[1],
                _rel(item[0], repo_path),
            )
        )
        still_oversized: list[tuple[Path, int]] = []
        full: set[ContentKind] = set()
        for file_path, size in oversized:
            kind = content_of(file_path)
            if kind in full or included_bytes + size > thresholds.max_total_bytes:
                full.add(kind)
                still_oversized.append((file_path, size))
                continue
            included_bytes += size
        recovered = len(oversized) - len(still_oversized)
        if recovered:
            logger.debug(
                f"Recovered {recovered} Oversized file(s) under the Soft Limit"
            )
        oversized = still_oversized

    exclusions: list[Exclusion] = list(ignored_exclusions)
    exclusions.extend(
        Exclusion(
            path=_rel(file_path, repo_path),
            category="oversized",
            path_type="file",
            size_bytes=size,
            reason=(
                f"file exceeds the {limit_name} max_file_bytes "
                f"({thresholds.max_file_bytes})"
            ),
            content=content_of(file_path),
        )
        for file_path, size in oversized
    )
    exclusions.extend(
        Exclusion(
            path=_rel(file_path, repo_path),
            category="trimmed",
            path_type="file",
            size_bytes=size,
            reason=f"trimmed to fit max_total_bytes ({thresholds.max_total_bytes})",
            content=content_of(file_path),
        )
        for file_path, size in trimmed
    )
    exclusions.sort(key=lambda item: item.path)

    logger.info(
        f"Built plan for {repo_path}: scanned={total_scanned_bytes} "
        f"included={included_bytes} excluded={len(exclusions)}"
    )

    return SyncPlan(
        repo_path=repo_path,
        thresholds=thresholds,
        total_scanned_bytes=total_scanned_bytes,
        included_bytes=included_bytes,
        ignore_source=ignore_rules.source,
        ignore_file_name=ignore_rules.ignore_file_name,
        ignore_dir_patterns=list(ignore_rules.dir_patterns),
        ignore_file_patterns=list(ignore_rules.file_patterns),
        exclusions=exclusions,
        git_warning=uncommitted.warning,
    )


_EXCLUSION_CATEGORIES: tuple[ExclusionCategory, ...] = (
    "ignored",
    "oversized",
    "trimmed",
)


def _format_optional_size(value: int | None) -> str:
    return "-" if value is None else _format_size(value)


def summary_text(plan: SyncPlan, machine: str, repo_folder: Path) -> str:
    now = datetime.now(timezone.utc).isoformat()
    lines = [
        "private-sync summary",
        f"timestamp_utc={now}",
        f"repo={plan.repo_path}",
        f"machine={machine}",
        f"repo_folder={repo_folder}",
        f"total_scanned_bytes={plan.total_scanned_bytes}",
        f"included_bytes={plan.included_bytes}",
        f"excluded_count={len(plan.exclusions)}",
    ]
    lines.extend(
        f"{category}_count={len(plan.exclusions_in(category))}"
        for category in _EXCLUSION_CATEGORIES
    )
    lines.extend(
        [
            f"max_total_bytes={plan.thresholds.max_total_bytes}",
            f"max_file_bytes={plan.thresholds.max_file_bytes}",
            f"ignore_source={plan.ignore_source}",
            f"ignore_file={plan.ignore_file_name}",
            f"ignore_dir_patterns={','.join(plan.ignore_dir_patterns)}",
            f"ignore_file_patterns={','.join(plan.ignore_file_patterns)}",
            f"human_total_scanned={_format_size(plan.total_scanned_bytes)}",
            f"human_included={_format_size(plan.included_bytes)}",
            f"human_max_total={_format_size(plan.thresholds.max_total_bytes)}",
            f"human_max_file={_format_size(plan.thresholds.max_file_bytes)}",
            f"git_warning={plan.git_warning or ''}",
        ]
    )
    for category in _EXCLUSION_CATEGORIES:
        lines.extend(["", f"[{category}]"])
        items = plan.exclusions_in(category)
        if not items:
            lines.append("none")
        for item in items:
            size = "-" if item.size_bytes is None else str(item.size_bytes)
            lines.append(
                "\t".join(
                    [
                        item.path_type,
                        item.content or "-",
                        size,
                        _format_optional_size(item.size_bytes),
                        item.path,
                        item.reason,
                    ]
                )
            )
    lines.append("")
    return "\n".join(lines)


def _exclusion_data(item: Exclusion) -> dict[str, object]:
    return {
        "path": item.path,
        "category": item.category,
        "path_type": item.path_type,
        "size_bytes": item.size_bytes,
        "human_size": (
            None if item.size_bytes is None else _format_size(item.size_bytes)
        ),
        "reason": item.reason,
        "rule_source": item.rule_source,
        "pattern": item.pattern,
        "content": item.content,
    }


def summary_data(plan: SyncPlan, machine: str, repo_folder: Path) -> dict[str, object]:
    timestamp = datetime.now(timezone.utc).isoformat()
    totals: dict[str, object] = {
        "total_scanned_bytes": plan.total_scanned_bytes,
        "included_bytes": plan.included_bytes,
        "excluded_count": len(plan.exclusions),
    }
    for category in _EXCLUSION_CATEGORIES:
        totals[f"{category}_count"] = len(plan.exclusions_in(category))
    totals["human_total_scanned"] = _format_size(plan.total_scanned_bytes)
    totals["human_included"] = _format_size(plan.included_bytes)
    thresholds: dict[str, object] = {
        "max_total_bytes": plan.thresholds.max_total_bytes,
        "max_file_bytes": plan.thresholds.max_file_bytes,
        "human_max_total": _format_size(plan.thresholds.max_total_bytes),
        "human_max_file": _format_size(plan.thresholds.max_file_bytes),
    }
    data: dict[str, object] = {
        "schema_version": SUMMARY_JSON_SCHEMA_VERSION,
        "generated_at_utc": timestamp,
        "repo": str(plan.repo_path),
        "machine": machine,
        "repo_folder": str(repo_folder),
        "ignore_rules": {
            "source": plan.ignore_source,
            "ignore_file_name": plan.ignore_file_name,
            "directory_patterns": plan.ignore_dir_patterns,
            "file_patterns": plan.ignore_file_patterns,
        },
        "totals": totals,
        "thresholds": thresholds,
        "git_warning": plan.git_warning,
    }
    for category in _EXCLUSION_CATEGORIES:
        data[category] = [
            _exclusion_data(item) for item in plan.exclusions_in(category)
        ]
    data["exclusions"] = [_exclusion_data(item) for item in plan.exclusions]
    return data


def oversized_report_text(plan: SyncPlan) -> str:
    lines = [
        "private-sync oversized report (All-or-Nothing Mode)",
        f"repo={plan.repo_path}",
        f"total_scanned_bytes={plan.total_scanned_bytes}",
        f"max_total_bytes={plan.thresholds.max_total_bytes}",
        f"human_total_scanned={_format_size(plan.total_scanned_bytes)}",
        f"human_max_total={_format_size(plan.thresholds.max_total_bytes)}",
    ]
    if plan.estimated_compressed_bytes is not None:
        lines.append(
            f"estimated_compressed_bytes={plan.estimated_compressed_bytes} "
            "(heuristic gzip estimate based on file extension; actual ratio varies)"
        )
        lines.append(
            "human_estimated_compressed="
            f"{_format_size(plan.estimated_compressed_bytes)}"
        )
    lines.extend(["", "[largest_files]"])
    if not plan.largest_files:
        lines.append("none")
    else:
        for item in plan.largest_files:
            lines.append(
                "\t".join(
                    [
                        item.path,
                        str(item.size_bytes),
                        _format_size(item.size_bytes),
                    ]
                )
            )
    lines.extend(["", "[largest_directories]"])
    if not plan.largest_directories:
        lines.append("none")
    else:
        for item in plan.largest_directories:
            lines.append(
                "\t".join(
                    [
                        item.path,
                        str(item.size_bytes),
                        _format_size(item.size_bytes),
                    ]
                )
            )
    lines.append("")
    return "\n".join(lines)


def write_summary(plan: SyncPlan, machine: str, repo_folder: Path) -> Path:
    """Write summary.txt into the Repo Folder's metadata directory on the Target."""
    output_path = repo_folder / METADATA_DIR_NAME / "summary.txt"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(summary_text(plan, machine, repo_folder), encoding="utf-8")
    return output_path


def write_summary_json(plan: SyncPlan, machine: str, repo_folder: Path) -> Path:
    """Write summary.json into the Repo Folder's metadata directory on the Target."""
    output_path = repo_folder / METADATA_DIR_NAME / "summary.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(summary_data(plan, machine, repo_folder), indent=2) + "\n",
        encoding="utf-8",
    )
    return output_path
