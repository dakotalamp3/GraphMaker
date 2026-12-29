"""Fast repository file walker with .gitignore support, hashing, and classification."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from graphmaker.config import (
    DEFAULT_IGNORE_DIRS,
    DEFAULT_IGNORE_EXTENSIONS,
    EXTENSION_TO_LANGUAGE,
)

_TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec|specs|unittest|unittests|gtest|autotest)(?:/|$)"
    r"|(?:^|/)(?:test_[^/]+|[^/]+_(?:test|tests|spec)|[^/]+\.(?:test|spec))\.[A-Za-z0-9]+$"
    r"|(?:^|/)[^/]*Tests?\.(?:cs|java|cpp|cc|h|hpp)$",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ScannedFile:
    abs_path: Path
    rel_path: str  # POSIX-style forward slashes
    language: str
    size_bytes: int
    mtime_ns: int
    sha256: str
    line_count: int
    is_test: bool
    module_name: str
    text: str


@dataclass(slots=True)
class _IgnoreRule:
    pattern: str
    negated: bool
    dir_only: bool
    anchored: bool
    base_rel: str


def _parse_gitignore(path: Path, base_rel: str) -> list[_IgnoreRule]:
    rules: list[_IgnoreRule] = []
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return rules
    for line in raw_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        negated = stripped.startswith("!")
        if negated:
            stripped = stripped[1:].strip()
            if not stripped:
                continue
        dir_only = stripped.endswith("/")
        if dir_only:
            stripped = stripped.rstrip("/")
        anchored = stripped.startswith("/") or "/" in stripped
        stripped = stripped.lstrip("/")
        rules.append(
            _IgnoreRule(
                pattern=stripped,
                negated=negated,
                dir_only=dir_only,
                anchored=anchored,
                base_rel=base_rel,
            )
        )
    return rules


def _matches_gitignore(rel_path: str, is_dir: bool, rules: list[_IgnoreRule]) -> bool:
    ignored = False
    name = rel_path.rsplit("/", 1)[-1]
    for rule in rules:
        if rule.dir_only and not is_dir:
            continue
        if rule.base_rel:
            prefix = rule.base_rel + "/"
            if not rel_path.startswith(prefix):
                continue
            target = rel_path[len(prefix) :]
        else:
            target = rel_path
        matched = (
            fnmatch.fnmatch(target, rule.pattern)
            or fnmatch.fnmatch(target, f"*/{rule.pattern}")
            if rule.anchored
            else fnmatch.fnmatch(name, rule.pattern)
        )
        if matched:
            ignored = not rule.negated
    return ignored


def detect_language(path: Path) -> str | None:
    """Return canonical GraphMaker language key for supported files, or None."""
    name_low = path.name.lower()
    if name_low.endswith(".min.js") or name_low.endswith(".min.css"):
        return None
    ext = path.suffix.lower()
    return EXTENSION_TO_LANGUAGE.get(ext)


def detect_is_test(rel_path: str) -> bool:
    return bool(_TEST_PATH_RE.search(rel_path))


def infer_module_name(rel_path: str) -> str:
    """Infer logical module name from top-level directory structure."""
    parts = rel_path.split("/")
    if len(parts) == 1:
        return "(root)"
    if parts[0] in ("src", "lib", "packages", "apps", "modules") and len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def _is_binary(data: bytes) -> bool:
    sample = data[:4096]
    return b"\x00" in sample


def decode_source_bytes(data: bytes) -> str:
    """Decode UTF-8 (with or without BOM), falling back to cp1251/latin-1."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("cp1251")
        except UnicodeDecodeError:
            return data.decode("latin-1", errors="replace")


def walk_repository(
    root_path: Path,
    *,
    ignore_dirs: frozenset[str] = DEFAULT_IGNORE_DIRS,
    ignore_extensions: frozenset[str] = DEFAULT_IGNORE_EXTENSIONS,
    max_file_size_bytes: int = 2 * 1024 * 1024,
    existing_mtimes: dict[str, tuple[int, int, str]] | None = None,
) -> tuple[list[ScannedFile], set[str]]:
    """Walk repository and return (changed_or_new_files, all_seen_rel_paths).

    If ``existing_mtimes`` maps ``rel_path -> (mtime_ns, size_bytes, sha256)``,
    unchanged files (matching mtime_ns and size_bytes) are skipped without
    re-reading or re-hashing, while still appearing in ``all_seen_rel_paths``.
    """
    root = Path(root_path).resolve()
    changed: list[ScannedFile] = []
    seen_paths: set[str] = set()
    rules_by_dir: dict[str, list[_IgnoreRule]] = {"": []}

    root_gi = root / ".gitignore"
    if root_gi.is_file():
        rules_by_dir[""] = _parse_gitignore(root_gi, "")

    for dirpath_str, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirpath = Path(dirpath_str)
        rel_dir = "" if dirpath == root else dirpath.relative_to(root).as_posix()

        # Inherit parent gitignore rules + local .gitignore
        parent_rel = "" if "/" not in rel_dir else rel_dir.rsplit("/", 1)[0]
        active_rules = list(rules_by_dir.get(parent_rel if rel_dir else "", []))
        if rel_dir:
            local_gi = dirpath / ".gitignore"
            if local_gi.is_file():
                active_rules.extend(_parse_gitignore(local_gi, rel_dir))
            rules_by_dir[rel_dir] = active_rules

        # Filter subdirectories in place
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname in ignore_dirs:
                continue
            d_rel = f"{rel_dir}/{dname}" if rel_dir else dname
            if active_rules and _matches_gitignore(d_rel, True, active_rules):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = dirpath / fname
            ext = fpath.suffix.lower()
            if ext in ignore_extensions:
                continue
            language = detect_language(fpath)
            if language is None:
                continue

            rel_path = f"{rel_dir}/{fname}" if rel_dir else fname
            if active_rules and _matches_gitignore(rel_path, False, active_rules):
                continue

            try:
                st = fpath.stat()
            except OSError:
                continue
            if st.st_size > max_file_size_bytes:
                continue

            seen_paths.add(rel_path)

            if existing_mtimes is not None and rel_path in existing_mtimes:
                old_mtime, old_size, _old_sha = existing_mtimes[rel_path]
                if old_mtime == st.st_mtime_ns and old_size == st.st_size:
                    continue

            try:
                raw = fpath.read_bytes()
            except OSError:
                continue
            if _is_binary(raw):
                continue

            sha = hashlib.sha256(raw).hexdigest()
            if existing_mtimes is not None and rel_path in existing_mtimes:
                if existing_mtimes[rel_path][2] == sha:
                    # Content identical even though mtime changed
                    continue

            text = decode_source_bytes(raw)
            line_count = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
            changed.append(
                ScannedFile(
                    abs_path=fpath,
                    rel_path=rel_path,
                    language=language,
                    size_bytes=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                    sha256=sha,
                    line_count=line_count,
                    is_test=detect_is_test(rel_path),
                    module_name=infer_module_name(rel_path),
                    text=text,
                )
            )

    return changed, seen_paths
