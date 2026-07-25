from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path

from private_sync.compression_estimate import estimate_compressed_bytes
from private_sync.defaults import (
    DEFAULT_IGNORE_DIR_PATTERNS,
    DEFAULT_IGNORE_FILE_PATTERNS,
    DEFAULT_IGNORE_FILENAME,
)

BYTES_PER_MB = 1024 * 1024
DEFAULT_MAX_TOTAL_MB = 50
DEFAULT_PER_FILE_RATIO = 0.10
DEFAULT_PER_DIR_RATIO = 0.35
SUMMARY_JSON_SCHEMA_VERSION = "1.0"
_OVERSIZED_TOP_FILES = 20
_OVERSIZED_TOP_DIRS = 10

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Exclusion:
    path: str
    kind: str
    size_bytes: int
    reason: str


@dataclass(frozen=True)
class Thresholds:
    max_total_bytes: int
    max_file_bytes: int
    max_dir_bytes: int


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
    largest_files: list[Exclusion] = field(default_factory=list)
    largest_directories: list[Exclusion] = field(default_factory=list)
    estimated_compressed_bytes: int | None = None

    @property
    def excluded_paths(self) -> list[str]:
        return [item.path for item in self.exclusions]

    @property
    def oversized(self) -> bool:
        return self.total_scanned_bytes > self.thresholds.max_total_bytes

    @property
    def default_ignored_exclusions(self) -> list[Exclusion]:
        return [item for item in self.exclusions if _is_default_ignored(item)]

    @property
    def other_exclusions(self) -> list[Exclusion]:
        return [item for item in self.exclusions if not _is_default_ignored(item)]


def mb_to_bytes(value_mb: float) -> int:
    return int(value_mb * BYTES_PER_MB)


def is_repo(path: Path) -> bool:
    return path.is_dir() and (path / ".git").exists()


def discover_repos(source: Path) -> list[Path]:
    if is_repo(source):
        return [source]

    repos: list[Path] = []
    for item in sorted(source.rglob("*")):
        if is_repo(item):
            repos.append(item)
    return sorted(set(repos))  # Remove duplicates and keep sorted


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
                        kind="ignored-directory",
                        size_bytes=0,
                        reason=(
                            f"ignored by {ignore_rules.source} directory pattern "
                            f"{matched!r}"
                        ),
                    )
                )
            else:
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
                        kind="ignored-file",
                        size_bytes=0,
                        reason=(
                            f"ignored by {ignore_rules.source} file pattern "
                            f"{matched!r}"
                        ),
                    )
                )
                continue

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


def _leaf_directories(directory_sizes: dict[Path, int], repo_path: Path) -> list[Path]:
    directories = [path for path in directory_sizes if path != repo_path]
    leaves: list[Path] = []
    for directory in directories:
        has_child_dir = any(
            other != directory and directory in other.parents for other in directories
        )
        if not has_child_dir:
            leaves.append(directory)
    return leaves


def _default_thresholds(
    max_total_bytes: int, max_file_bytes: int | None, max_dir_bytes: int | None
) -> Thresholds:
    file_limit = max_file_bytes or max(
        int(max_total_bytes * DEFAULT_PER_FILE_RATIO), mb_to_bytes(5)
    )
    dir_limit = max_dir_bytes or max(
        int(max_total_bytes * DEFAULT_PER_DIR_RATIO), mb_to_bytes(10)
    )
    return Thresholds(
        max_total_bytes=max_total_bytes,
        max_file_bytes=file_limit,
        max_dir_bytes=dir_limit,
    )


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _format_size(value: int, human_readable: bool) -> str:
    if not human_readable:
        return str(value)

    units = ["B", "KB", "MB", "GB", "TB"]
    current = float(value)
    for unit in units:
        if current < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(current)}{unit}"
            return f"{current:.1f}{unit}"
        current /= 1024
    return f"{value}B"


def _is_default_ignored(item: Exclusion) -> bool:
    return item.kind.startswith("ignored-") and "ignored by defaults" in item.reason


def _pick_best_recovery_group(
    candidates: list[Exclusion], remaining_capacity: int
) -> list[Exclusion]:
    eligible = [item for item in candidates if item.size_bytes <= remaining_capacity]
    if not eligible:
        return []

    best_group = [max(eligible, key=lambda item: item.size_bytes)]
    best_total = best_group[0].size_bytes

    ordered = sorted(eligible, key=lambda item: item.size_bytes)
    left = 0
    right = len(ordered) - 1
    while left < right:
        total = ordered[left].size_bytes + ordered[right].size_bytes
        if total > remaining_capacity:
            right -= 1
            continue
        if total > best_total:
            best_group = [ordered[left], ordered[right]]
            best_total = total
        left += 1

    return best_group


def _recover_soft_exclusions(
    base_included_size: int,
    max_total_bytes: int,
    soft_candidates: list[Exclusion],
) -> tuple[int, set[tuple[str, str]]]:
    remaining_capacity = max_total_bytes - base_included_size
    recovered_keys: set[tuple[str, str]] = set()
    recovered_size = base_included_size
    available = [item for item in soft_candidates if item.size_bytes > 0]

    while remaining_capacity > 0 and available:
        group = _pick_best_recovery_group(available, remaining_capacity)
        if not group:
            break

        for item in group:
            recovered_keys.add((item.kind, item.path))
            recovered_size += item.size_bytes
            remaining_capacity -= item.size_bytes
            available.remove(item)

    return recovered_size, recovered_keys


def _optimize_selected_files(
    selected_files: list[tuple[Path, int]],
    unselected_candidates: list[Exclusion],
    max_total_bytes: int,
) -> tuple[int, set[tuple[str, str]]]:
    selected = list(selected_files)
    selected_size = sum(size for _, size in selected)
    recovered_keys: set[tuple[str, str]] = set()
    available = [item for item in unselected_candidates if item.kind == "file"]

    while available:
        remaining_capacity = max_total_bytes - selected_size
        directly_fit = [
            item for item in available if item.size_bytes <= remaining_capacity
        ]
        if directly_fit:
            best_fit = max(directly_fit, key=lambda item: item.size_bytes)
            recovered_keys.add((best_fit.kind, best_fit.path))
            selected.append((Path(best_fit.path), best_fit.size_bytes))
            selected_size += best_fit.size_bytes
            available.remove(best_fit)
            continue

        best_swap: tuple[int, Exclusion, tuple[Path, int]] | None = None
        for candidate in available:
            for existing in sorted(selected, key=lambda item: item[1]):
                swapped_size = selected_size - existing[1] + candidate.size_bytes
                if swapped_size > max_total_bytes or swapped_size <= selected_size:
                    continue
                gain = swapped_size - selected_size
                if best_swap is None or gain > best_swap[0]:
                    best_swap = (gain, candidate, existing)

        if best_swap is None:
            break

        _, candidate, existing = best_swap
        selected.remove(existing)
        selected.append((Path(candidate.path), candidate.size_bytes))
        selected_size = selected_size - existing[1] + candidate.size_bytes
        recovered_keys.add((candidate.kind, candidate.path))
        available.remove(candidate)

    return selected_size, recovered_keys


def build_sync_plan(
    repo_path: Path,
    max_total_mb: float = DEFAULT_MAX_TOTAL_MB,
    max_file_mb: float | None = None,
    max_dir_mb: float | None = None,
    bypass_size_exclusions: bool = False,
) -> SyncPlan:
    repo_path = repo_path.resolve()
    ignore_rules = _load_ignore_rules(repo_path)
    explicit_file_limit = max_file_mb is not None
    explicit_dir_limit = max_dir_mb is not None
    logger.debug(
        f"Using ignore rules source={ignore_rules.source} "
        f"dir_patterns={len(ignore_rules.dir_patterns)} "
        f"file_patterns={len(ignore_rules.file_patterns)}"
    )

    max_total_bytes = mb_to_bytes(max_total_mb)
    max_file_bytes = mb_to_bytes(max_file_mb) if max_file_mb is not None else None
    max_dir_bytes = mb_to_bytes(max_dir_mb) if max_dir_mb is not None else None
    thresholds = _default_thresholds(max_total_bytes, max_file_bytes, max_dir_bytes)

    all_files, dir_sizes, ignored_exclusions = _collect_scan_data(
        repo_path, ignore_rules
    )
    total_scanned_bytes = sum(size for _, size in all_files)

    if bypass_size_exclusions:
        largest_files: list[Exclusion] = []
        largest_directories: list[Exclusion] = []
        oversized = total_scanned_bytes > thresholds.max_total_bytes
        if oversized:
            largest_files = [
                Exclusion(
                    path=_rel(file_path, repo_path),
                    kind="file",
                    size_bytes=size,
                    reason="large contributor to total scanned size",
                )
                for file_path, size in sorted(
                    all_files, key=lambda item: item[1], reverse=True
                )[:_OVERSIZED_TOP_FILES]
            ]
            leaf_dirs = _leaf_directories(dir_sizes, repo_path)
            largest_directories = [
                Exclusion(
                    path=_rel(directory, repo_path),
                    kind="directory",
                    size_bytes=dir_sizes[directory],
                    reason="large contributor to total scanned size",
                )
                for directory in sorted(
                    leaf_dirs, key=lambda item: dir_sizes[item], reverse=True
                )[:_OVERSIZED_TOP_DIRS]
            ]

        estimated_compressed_bytes = (
            estimate_compressed_bytes(all_files) if oversized else None
        )

        logger.info(
            f"Built bypass plan for {repo_path}: scanned={total_scanned_bytes} "
            f"oversized={oversized}"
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

    excluded_dirs: set[Path] = set()
    exclusions: list[Exclusion] = list(ignored_exclusions)
    soft_candidates: list[Exclusion] = []

    leaf_dirs = _leaf_directories(dir_sizes, repo_path)
    for directory in sorted(leaf_dirs, key=lambda item: len(item.parts), reverse=True):
        size = dir_sizes[directory]
        if size > thresholds.max_dir_bytes:
            excluded_dirs.add(directory)
            exclusion = Exclusion(
                path=_rel(directory, repo_path),
                kind="directory",
                size_bytes=size,
                reason=(
                    "directory exceeds max_dir_bytes " f"({thresholds.max_dir_bytes})"
                ),
            )
            if explicit_dir_limit:
                exclusions.append(exclusion)
            else:
                soft_candidates.append(exclusion)

    included_files: list[tuple[Path, int]] = []
    for file_path, size in sorted(all_files, key=lambda item: item[1], reverse=True):
        if any(parent in excluded_dirs for parent in file_path.parents):
            continue

        if size > thresholds.max_file_bytes:
            exclusion = Exclusion(
                path=_rel(file_path, repo_path),
                kind="file",
                size_bytes=size,
                reason=f"file exceeds max_file_bytes ({thresholds.max_file_bytes})",
            )
            if explicit_file_limit:
                exclusions.append(exclusion)
            else:
                soft_candidates.append(exclusion)
            continue

        included_files.append((file_path, size))

    included_files.sort(key=lambda item: item[1], reverse=True)
    selected_files = list(included_files)
    trimmed_file_exclusions: list[Exclusion] = []
    running_size = sum(size for _, size in selected_files)
    for file_path, size in list(selected_files):
        if running_size <= thresholds.max_total_bytes:
            break
        running_size -= size
        selected_files.remove((file_path, size))
        trimmed_file_exclusions.append(
            Exclusion(
                path=_rel(file_path, repo_path),
                kind="file",
                size_bytes=size,
                reason=f"trimmed to fit max_total_bytes ({thresholds.max_total_bytes})",
            )
        )

    if not explicit_file_limit or not explicit_dir_limit:
        recovered_file_keys: set[tuple[str, str]] = set()
        if not explicit_file_limit:
            running_size, recovered_file_keys = _optimize_selected_files(
                selected_files=selected_files,
                unselected_candidates=soft_candidates + trimmed_file_exclusions,
                max_total_bytes=thresholds.max_total_bytes,
            )

        recovered_size, recovered_keys = _recover_soft_exclusions(
            base_included_size=running_size,
            max_total_bytes=thresholds.max_total_bytes,
            soft_candidates=[
                item
                for item in soft_candidates
                if (item.kind, item.path) not in recovered_file_keys
            ],
        )
        running_size = recovered_size
        exclusions.extend(
            item
            for item in soft_candidates
            if (item.kind, item.path) not in recovered_keys
            and (item.kind, item.path) not in recovered_file_keys
        )
        exclusions.extend(
            item
            for item in trimmed_file_exclusions
            if (item.kind, item.path) not in recovered_file_keys
        )
        if recovered_keys:
            recovered_count = len(recovered_keys) + len(recovered_file_keys)
            logger.debug(
                f"Recovered {recovered_count} soft exclusions to better fill target"
            )
    else:
        exclusions.extend(trimmed_file_exclusions)
        exclusions.extend(soft_candidates)

    deduped: dict[tuple[str, str], Exclusion] = {}
    for item in exclusions:
        deduped[(item.kind, item.path)] = item
    exclusions = sorted(deduped.values(), key=lambda item: item.path)

    logger.info(
        f"Built plan for {repo_path}: scanned={total_scanned_bytes} "
        f"included={running_size} excluded={len(exclusions)}"
    )

    return SyncPlan(
        repo_path=repo_path,
        thresholds=thresholds,
        total_scanned_bytes=total_scanned_bytes,
        included_bytes=running_size,
        ignore_source=ignore_rules.source,
        ignore_file_name=ignore_rules.ignore_file_name,
        ignore_dir_patterns=list(ignore_rules.dir_patterns),
        ignore_file_patterns=list(ignore_rules.file_patterns),
        exclusions=exclusions,
    )


def summary_text(plan: SyncPlan, human_readable: bool = False) -> str:
    now = datetime.now(timezone.utc).isoformat()
    lines = [
        "private-sync summary",
        f"timestamp_utc={now}",
        f"repo={plan.repo_path}",
        f"total_scanned_bytes={plan.total_scanned_bytes}",
        f"included_bytes={plan.included_bytes}",
        f"excluded_count={len(plan.exclusions)}",
        f"default_ignored_count={len(plan.default_ignored_exclusions)}",
        f"other_excluded_count={len(plan.other_exclusions)}",
        f"max_total_bytes={plan.thresholds.max_total_bytes}",
        f"max_file_bytes={plan.thresholds.max_file_bytes}",
        f"max_dir_bytes={plan.thresholds.max_dir_bytes}",
        f"ignore_source={plan.ignore_source}",
        f"ignore_file={plan.ignore_file_name}",
        f"ignore_dir_patterns={','.join(plan.ignore_dir_patterns)}",
        f"ignore_file_patterns={','.join(plan.ignore_file_patterns)}",
        (
            "human_total_scanned="
            f"{_format_size(plan.total_scanned_bytes, human_readable)}"
        ),
        f"human_included={_format_size(plan.included_bytes, human_readable)}",
        (
            "human_max_total="
            f"{_format_size(plan.thresholds.max_total_bytes, human_readable)}"
        ),
        (
            "human_max_file="
            f"{_format_size(plan.thresholds.max_file_bytes, human_readable)}"
        ),
        (
            "human_max_dir="
            f"{_format_size(plan.thresholds.max_dir_bytes, human_readable)}"
        ),
        "",
        "[default_ignored]",
    ]
    if not plan.default_ignored_exclusions:
        lines.append("none")
    else:
        for item in plan.default_ignored_exclusions:
            lines.append(
                "\t".join(
                    [
                        item.kind,
                        str(item.size_bytes),
                        _format_size(item.size_bytes, human_readable),
                        item.path,
                        item.reason,
                    ]
                )
            )
    lines.extend(["", "[other_exclusions]"])
    if not plan.other_exclusions:
        lines.append("none")
    else:
        for item in plan.other_exclusions:
            lines.append(
                "\t".join(
                    [
                        item.kind,
                        str(item.size_bytes),
                        _format_size(item.size_bytes, human_readable),
                        item.path,
                        item.reason,
                    ]
                )
            )
    lines.append("")
    return "\n".join(lines)


def summary_data(plan: SyncPlan, human_readable: bool = False) -> dict[str, object]:
    timestamp = datetime.now(timezone.utc).isoformat()
    return {
        "schema_version": SUMMARY_JSON_SCHEMA_VERSION,
        "generated_at_utc": timestamp,
        "repo": str(plan.repo_path),
        "ignore_rules": {
            "source": plan.ignore_source,
            "ignore_file_name": plan.ignore_file_name,
            "directory_patterns": plan.ignore_dir_patterns,
            "file_patterns": plan.ignore_file_patterns,
        },
        "totals": {
            "total_scanned_bytes": plan.total_scanned_bytes,
            "included_bytes": plan.included_bytes,
            "excluded_count": len(plan.exclusions),
            "default_ignored_count": len(plan.default_ignored_exclusions),
            "other_excluded_count": len(plan.other_exclusions),
            "human_total_scanned": _format_size(
                plan.total_scanned_bytes, human_readable
            ),
            "human_included": _format_size(plan.included_bytes, human_readable),
        },
        "thresholds": {
            "max_total_bytes": plan.thresholds.max_total_bytes,
            "max_file_bytes": plan.thresholds.max_file_bytes,
            "max_dir_bytes": plan.thresholds.max_dir_bytes,
            "human_max_total": _format_size(
                plan.thresholds.max_total_bytes, human_readable
            ),
            "human_max_file": _format_size(
                plan.thresholds.max_file_bytes, human_readable
            ),
            "human_max_dir": _format_size(
                plan.thresholds.max_dir_bytes, human_readable
            ),
        },
        "default_ignored_exclusions": [
            {
                "path": item.path,
                "kind": item.kind,
                "size_bytes": item.size_bytes,
                "human_size": _format_size(item.size_bytes, human_readable),
                "reason": item.reason,
            }
            for item in plan.default_ignored_exclusions
        ],
        "other_exclusions": [
            {
                "path": item.path,
                "kind": item.kind,
                "size_bytes": item.size_bytes,
                "human_size": _format_size(item.size_bytes, human_readable),
                "reason": item.reason,
            }
            for item in plan.other_exclusions
        ],
        "exclusions": [
            {
                "path": item.path,
                "kind": item.kind,
                "size_bytes": item.size_bytes,
                "human_size": _format_size(item.size_bytes, human_readable),
                "reason": item.reason,
            }
            for item in plan.exclusions
        ],
    }


def oversized_report_text(plan: SyncPlan, human_readable: bool = False) -> str:
    lines = [
        "private-sync oversized report (size exclusions bypassed)",
        f"repo={plan.repo_path}",
        f"total_scanned_bytes={plan.total_scanned_bytes}",
        f"max_total_bytes={plan.thresholds.max_total_bytes}",
        (
            "human_total_scanned="
            f"{_format_size(plan.total_scanned_bytes, human_readable)}"
        ),
        (
            "human_max_total="
            f"{_format_size(plan.thresholds.max_total_bytes, human_readable)}"
        ),
    ]
    if plan.estimated_compressed_bytes is not None:
        lines.append(
            f"estimated_compressed_bytes={plan.estimated_compressed_bytes} "
            "(heuristic gzip estimate based on file extension; actual ratio varies)"
        )
        lines.append(
            "human_estimated_compressed="
            f"{_format_size(plan.estimated_compressed_bytes, human_readable)}"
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
                        _format_size(item.size_bytes, human_readable),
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
                        _format_size(item.size_bytes, human_readable),
                    ]
                )
            )
    lines.append("")
    return "\n".join(lines)


def write_summary(
    plan: SyncPlan,
    summary_dir_name: str = ".private-sync",
    summary_filename: str = "summary.txt",
    human_readable: bool = False,
) -> Path:
    summary_dir = plan.repo_path / summary_dir_name
    summary_dir.mkdir(parents=True, exist_ok=True)
    output_path = summary_dir / summary_filename
    output_path.write_text(
        summary_text(plan, human_readable=human_readable), encoding="utf-8"
    )
    return output_path


def write_summary_json(
    plan: SyncPlan,
    summary_dir_name: str = ".private-sync",
    summary_filename: str = "summary.json",
    human_readable: bool = False,
) -> Path:
    summary_dir = plan.repo_path / summary_dir_name
    summary_dir.mkdir(parents=True, exist_ok=True)
    output_path = summary_dir / summary_filename
    output_path.write_text(
        json.dumps(summary_data(plan, human_readable=human_readable), indent=2) + "\n",
        encoding="utf-8",
    )
    return output_path
