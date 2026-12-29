"""Repository registration for both local folders and remote Git URLs."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from graphmaker.config import GraphMakerConfig
from graphmaker.storage.queries import RepoRecord, StorageQueries

_GIT_URL_RE = re.compile(
    r"^(?:https?://|ssh://|git://|file://|git@[^:]+:)",
    re.IGNORECASE,
)
_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def is_git_url(source: str) -> bool:
    return bool(_GIT_URL_RE.match(source.strip()))


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _slugify(value: str) -> str:
    cleaned = _SLUG_RE.sub("-", value.strip()).strip("-._")
    return cleaned.lower() or "repo"


def _derive_git_repo_name(url: str) -> str:
    trimmed = url.strip().rstrip("/")
    if trimmed.endswith(".git"):
        trimmed = trimmed[:-4]
    # Support git@host:owner/repo and https://host/owner/repo
    if ":" in trimmed and not trimmed.startswith(("http://", "https://", "ssh://", "file://", "git://")):
        path_part = trimmed.split(":", 1)[1]
    else:
        parts = trimmed.split("/")
        path_part = "/".join(parts[-2:]) if len(parts) >= 2 else parts[-1]
    return path_part.strip("/") or "git-repo"


def _run_git(args: list[str], cwd: Path | None = None, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def detect_git_info(path: Path) -> tuple[str | None, str | None, str | None]:
    """Return (commit_sha, branch, origin_url) if path is inside a git repo."""
    if not path.is_dir():
        return None, None, None
    head = _run_git(["rev-parse", "HEAD"], cwd=path, timeout=10)
    if head.returncode != 0:
        return None, None, None
    commit_sha = head.stdout.strip() or None
    branch_proc = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path, timeout=10)
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None
    remote_proc = _run_git(["config", "--get", "remote.origin.url"], cwd=path, timeout=10)
    remote_url = remote_proc.stdout.strip() if remote_proc.returncode == 0 else None
    return commit_sha, branch, remote_url


class RepoManager:
    """Manages local folder and cached Git repository registrations."""

    def __init__(self, config: GraphMakerConfig, queries: StorageQueries) -> None:
        self.config = config
        self.queries = queries
        self.config.ensure_dirs()

    def register_or_update(
        self,
        source: str,
        *,
        name: str | None = None,
        branch: str | None = None,
    ) -> RepoRecord:
        """Register a local directory or clone/pull a Git repository URL."""
        source = source.strip()
        if is_git_url(source):
            return self._register_git(source, name=name, branch=branch)
        return self._register_local(source, name=name)

    def _register_local(self, path_str: str, *, name: str | None = None) -> RepoRecord:
        root = Path(path_str).expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Local repository directory not found: {root}")

        # Reuse existing record if already registered for the exact same root_path
        existing = self.queries.find_repository(str(root))
        repo_name = name or (existing.name if existing else root.name)
        if existing:
            repo_id = existing.id
        else:
            base_slug = _slugify(repo_name)
            if self.queries.get_repository(base_slug) is None:
                repo_id = base_slug
            else:
                suffix = hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:6]
                repo_id = f"{base_slug}-{suffix}"

        commit_sha, git_branch, remote_url = detect_git_info(root)
        return self.queries.upsert_repository(
            repo_id=repo_id,
            name=repo_name,
            source_type="local",
            root_path=str(root),
            remote_url=remote_url,
            branch=git_branch,
            last_commit_sha=commit_sha,
            created_at=existing.created_at if existing else _now_iso(),
            lsp_config=existing.lsp_config if existing else {},
        )

    def _register_git(
        self,
        remote_url: str,
        *,
        name: str | None = None,
        branch: str | None = None,
    ) -> RepoRecord:
        derived_name = name or _derive_git_repo_name(remote_url)
        existing = self.queries.find_repository(remote_url)
        if existing:
            repo_id = existing.id
            cache_dir = Path(existing.root_path)
        else:
            base_slug = _slugify(derived_name.replace("/", "__"))
            if self.queries.get_repository(base_slug) is None:
                repo_id = base_slug
            else:
                suffix = hashlib.sha1(remote_url.encode("utf-8")).hexdigest()[:6]
                repo_id = f"{base_slug}-{suffix}"
            cache_dir = self.config.repos_cache_dir / repo_id

        if (cache_dir / ".git").exists():
            # Pull latest changes for the target branch
            if branch:
                chk = _run_git(["checkout", branch], cwd=cache_dir)
                if chk.returncode != 0:
                    _run_git(["fetch", "origin", branch], cwd=cache_dir)
                    chk2 = _run_git(["checkout", "-B", branch, f"origin/{branch}"], cwd=cache_dir)
                    if chk2.returncode != 0:
                        raise RuntimeError(f"Failed to checkout branch '{branch}': {chk2.stderr.strip()}")
            pull = _run_git(["pull", "--ff-only"], cwd=cache_dir)
            if pull.returncode != 0:
                # Fallback to fetch + reset if non-ff remote history changed
                fetch = _run_git(["fetch", "--all", "--prune"], cwd=cache_dir)
                if fetch.returncode != 0:
                    raise RuntimeError(f"Failed to update git repo '{remote_url}': {fetch.stderr.strip()}")
        else:
            cache_dir.parent.mkdir(parents=True, exist_ok=True)
            clone_args = ["clone", "--depth", "1"]
            if branch:
                clone_args.extend(["--branch", branch])
            clone_args.extend([remote_url, str(cache_dir)])
            res = _run_git(clone_args)
            if res.returncode != 0:
                raise RuntimeError(f"git clone failed for '{remote_url}': {res.stderr.strip()}")

        commit_sha, active_branch, _ = detect_git_info(cache_dir)
        return self.queries.upsert_repository(
            repo_id=repo_id,
            name=derived_name,
            source_type="git",
            root_path=str(cache_dir.resolve()),
            remote_url=remote_url,
            branch=branch or active_branch,
            last_commit_sha=commit_sha,
            created_at=existing.created_at if existing else _now_iso(),
            lsp_config=existing.lsp_config if existing else {},
        )

    def resolve_repository(self, identifier: str | None = None) -> RepoRecord:
        """Resolve repository by ID/name/path, or auto-select when exactly one exists."""
        if identifier:
            repo = self.queries.find_repository(identifier)
            if repo is None:
                raise KeyError(f"Repository not found: {identifier}")
            return repo
        all_repos = self.queries.list_repositories()
        if len(all_repos) == 1:
            repo = self.queries.get_repository(all_repos[0]["id"])
            assert repo is not None
            return repo
        if not all_repos:
            raise KeyError("No repositories indexed yet. Call index_repository first.")
        names = ", ".join(r["id"] for r in all_repos[:10])
        raise ValueError(
            f"Multiple repositories exist ({names}). Specify repository_id explicitly."
        )

    def remove_repository(self, identifier: str, *, delete_cache: bool = True) -> dict[str, Any]:
        repo = self.resolve_repository(identifier)
        deleted = self.queries.delete_repository(repo.id)
        cache_removed = False
        if delete_cache and repo.source_type == "git":
            cache_path = Path(repo.root_path).resolve()
            try:
                cache_path.relative_to(self.config.repos_cache_dir.resolve())
                if cache_path.exists():
                    shutil.rmtree(cache_path)
                    cache_removed = True
            except ValueError:
                pass
        return {
            "removed": deleted,
            "repository_id": repo.id,
            "source_type": repo.source_type,
            "cache_removed": cache_removed,
        }
