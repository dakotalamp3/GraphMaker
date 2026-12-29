"""Index freshness verification against files on disk and Git HEAD."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from graphmaker.repos.manager import detect_git_info
from graphmaker.storage.db import Database
from graphmaker.storage.queries import RepoRecord


def check_freshness(db: Database, repo: RepoRecord, sample_limit: int = 50) -> dict[str, Any]:
    """Compare indexed files' mtime/size and commit SHA with current disk state."""
    root = Path(repo.root_path)
    if not root.is_dir():
        return {
            "exists": False,
            "is_fresh": False,
            "stale_count": 0,
            "missing_count": 0,
            "stale_files": [],
            "commit_match": False,
            "indexed_commit_sha": repo.last_commit_sha,
            "current_commit_sha": None,
        }

    rows = db.conn.execute(
        "SELECT rel_path, mtime_ns, size_bytes FROM files WHERE repo_id = ?",
        (repo.id,),
    ).fetchall()

    stale: list[str] = []
    missing: list[str] = []
    for r in rows:
        fpath = root / r["rel_path"]
        try:
            st = fpath.stat()
        except OSError:
            missing.append(r["rel_path"])
            continue
        if st.st_mtime_ns != int(r["mtime_ns"]) or st.st_size != int(r["size_bytes"]):
            stale.append(r["rel_path"])

    cur_sha, cur_branch, _ = detect_git_info(root)
    commit_match = (
        True
        if (repo.last_commit_sha is None and cur_sha is None)
        else (repo.last_commit_sha == cur_sha)
    )
    return {
        "exists": True,
        "is_fresh": (len(stale) == 0 and len(missing) == 0 and commit_match),
        "stale_count": len(stale),
        "missing_count": len(missing),
        "stale_files": stale[:sample_limit],
        "missing_files": missing[:sample_limit],
        "indexed_commit_sha": repo.last_commit_sha,
        "current_commit_sha": cur_sha,
        "branch": cur_branch or repo.branch,
        "commit_match": commit_match,
    }
