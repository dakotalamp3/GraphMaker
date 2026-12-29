"""Typed SQLite CRUD and FTS5 query helpers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from graphmaker.storage.db import Database

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_\u0400-\u04FF]+")


def build_fts_query(raw: str, prefix: bool = True) -> str:
    """Convert free-form user query into a safe FTS5 MATCH expression."""
    tokens = _FTS_TOKEN_RE.findall(raw.strip())
    if not tokens:
        return ""
    parts = [f'"{tok}"*' if prefix and len(tok) >= 2 else f'"{tok}"' for tok in tokens[:16]]
    return " AND ".join(parts)


def build_fts_or_query(raw: str, prefix: bool = True) -> str:
    """Convert natural-language question into an OR-based FTS5 query for recall."""
    tokens = [t for t in _FTS_TOKEN_RE.findall(raw.strip()) if len(t) >= 2]
    if not tokens:
        return build_fts_query(raw, prefix=prefix)
    seen: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low not in seen:
            seen.append(low)
        if len(seen) >= 20:
            break
    return " OR ".join(f'"{tok}"*' if prefix else f'"{tok}"' for tok in seen)


@dataclass(slots=True)
class RepoRecord:
    id: str
    name: str
    source_type: str
    root_path: str
    remote_url: str | None
    branch: str | None
    last_commit_sha: str | None
    indexed_at: str | None
    created_at: str
    lsp_config: dict[str, Any]


@dataclass(slots=True)
class FileRecord:
    id: int
    repo_id: str
    rel_path: str
    language: str
    size_bytes: int
    mtime_ns: int
    sha256: str
    line_count: int
    is_test: bool
    module_name: str


def _row_to_repo(row: Any) -> RepoRecord:
    return RepoRecord(
        id=row["id"],
        name=row["name"],
        source_type=row["source_type"],
        root_path=row["root_path"],
        remote_url=row["remote_url"],
        branch=row["branch"],
        last_commit_sha=row["last_commit_sha"],
        indexed_at=row["indexed_at"],
        created_at=row["created_at"],
        lsp_config=json.loads(row["lsp_config_json"] or "{}"),
    )


def _row_to_file(row: Any) -> FileRecord:
    return FileRecord(
        id=int(row["id"]),
        repo_id=row["repo_id"],
        rel_path=row["rel_path"],
        language=row["language"],
        size_bytes=int(row["size_bytes"]),
        mtime_ns=int(row["mtime_ns"]),
        sha256=row["sha256"],
        line_count=int(row["line_count"]),
        is_test=bool(row["is_test"]),
        module_name=row["module_name"],
    )


class StorageQueries:
    """High-level query and mutation methods over the GraphMaker SQLite DB."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # --- Repositories ---

    def upsert_repository(
        self,
        *,
        repo_id: str,
        name: str,
        source_type: str,
        root_path: str,
        remote_url: str | None = None,
        branch: str | None = None,
        last_commit_sha: str | None = None,
        indexed_at: str | None = None,
        created_at: str,
        lsp_config: dict[str, Any] | None = None,
    ) -> RepoRecord:
        lsp_json = json.dumps(lsp_config or {}, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO repositories (
                    id, name, source_type, root_path, remote_url, branch,
                    last_commit_sha, indexed_at, created_at, lsp_config_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    source_type = excluded.source_type,
                    root_path = excluded.root_path,
                    remote_url = excluded.remote_url,
                    branch = excluded.branch,
                    last_commit_sha = COALESCE(excluded.last_commit_sha, repositories.last_commit_sha),
                    indexed_at = COALESCE(excluded.indexed_at, repositories.indexed_at),
                    lsp_config_json = excluded.lsp_config_json
                """,
                (
                    repo_id,
                    name,
                    source_type,
                    root_path,
                    remote_url,
                    branch,
                    last_commit_sha,
                    indexed_at,
                    created_at,
                    lsp_json,
                ),
            )
        repo = self.get_repository(repo_id)
        assert repo is not None
        return repo

    def get_repository(self, repo_id: str) -> RepoRecord | None:
        row = self.db.conn.execute(
            "SELECT * FROM repositories WHERE id = ?", (repo_id,)
        ).fetchone()
        return _row_to_repo(row) if row else None

    def find_repository(self, identifier: str) -> RepoRecord | None:
        """Look up repository by exact id, name, root_path, or remote_url."""
        row = self.db.conn.execute(
            """
            SELECT * FROM repositories
            WHERE id = ? OR name = ? OR root_path = ? OR remote_url = ?
            LIMIT 1
            """,
            (identifier, identifier, identifier, identifier),
        ).fetchone()
        return _row_to_repo(row) if row else None

    def list_repositories(self, query: str | None = None) -> list[dict[str, Any]]:
        params: list[Any] = []
        where = ""
        if query:
            where = "WHERE r.id LIKE ? OR r.name LIKE ? OR r.root_path LIKE ?"
            like = f"%{query}%"
            params = [like, like, like]
        rows = self.db.conn.execute(
            f"""
            SELECT
                r.*,
                (SELECT COUNT(*) FROM files f WHERE f.repo_id = r.id) AS file_count,
                (SELECT COUNT(*) FROM symbols s WHERE s.repo_id = r.id) AS symbol_count,
                (SELECT COUNT(*) FROM edges e WHERE e.repo_id = r.id) AS edge_count,
                (SELECT COUNT(*) FROM memories m WHERE m.repo_id = r.id AND m.status = 'active') AS memory_count
            FROM repositories r
            {where}
            ORDER BY COALESCE(r.indexed_at, r.created_at) DESC
            """,
            params,
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            result.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "source_type": row["source_type"],
                    "root_path": row["root_path"],
                    "remote_url": row["remote_url"],
                    "branch": row["branch"],
                    "last_commit_sha": row["last_commit_sha"],
                    "indexed_at": row["indexed_at"],
                    "created_at": row["created_at"],
                    "lsp_config": json.loads(row["lsp_config_json"] or "{}"),
                    "file_count": int(row["file_count"]),
                    "symbol_count": int(row["symbol_count"]),
                    "edge_count": int(row["edge_count"]),
                    "memory_count": int(row["memory_count"]),
                }
            )
        return result

    def update_repository_index_meta(
        self,
        repo_id: str,
        *,
        indexed_at: str,
        last_commit_sha: str | None = None,
        branch: str | None = None,
    ) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE repositories
                SET indexed_at = ?,
                    last_commit_sha = COALESCE(?, last_commit_sha),
                    branch = COALESCE(?, branch)
                WHERE id = ?
                """,
                (indexed_at, last_commit_sha, branch, repo_id),
            )

    def update_repository_lsp_config(self, repo_id: str, lsp_config: dict[str, Any]) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE repositories SET lsp_config_json = ? WHERE id = ?",
                (json.dumps(lsp_config, ensure_ascii=False), repo_id),
            )

    def delete_repository(self, repo_id: str) -> bool:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM symbols_fts WHERE repo_id = ?", (repo_id,))
            conn.execute("DELETE FROM code_fts WHERE repo_id = ?", (repo_id,))
            conn.execute("DELETE FROM memories_fts WHERE repo_id = ?", (repo_id,))
            cur = conn.execute("DELETE FROM repositories WHERE id = ?", (repo_id,))
            return cur.rowcount > 0

    # --- Files ---

    def list_files(self, repo_id: str) -> list[FileRecord]:
        rows = self.db.conn.execute(
            "SELECT * FROM files WHERE repo_id = ? ORDER BY rel_path",
            (repo_id,),
        ).fetchall()
        return [_row_to_file(r) for r in rows]

    def get_file_by_path(self, repo_id: str, rel_path: str) -> FileRecord | None:
        row = self.db.conn.execute(
            "SELECT * FROM files WHERE repo_id = ? AND rel_path = ?",
            (repo_id, rel_path),
        ).fetchone()
        return _row_to_file(row) if row else None

    def upsert_file(
        self,
        *,
        repo_id: str,
        rel_path: str,
        language: str,
        size_bytes: int,
        mtime_ns: int,
        sha256: str,
        line_count: int,
        is_test: bool,
        module_name: str,
        content: str,
    ) -> int:
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM files WHERE repo_id = ? AND rel_path = ?",
                (repo_id, rel_path),
            ).fetchone()
            if existing:
                file_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE files
                    SET language = ?, size_bytes = ?, mtime_ns = ?, sha256 = ?,
                        line_count = ?, is_test = ?, module_name = ?
                    WHERE id = ?
                    """,
                    (
                        language,
                        size_bytes,
                        mtime_ns,
                        sha256,
                        line_count,
                        int(is_test),
                        module_name,
                        file_id,
                    ),
                )
                # Clear old symbols, outgoing edges, and FTS rows for this file
                conn.execute(
                    "DELETE FROM symbols_fts WHERE symbol_id IN (SELECT id FROM symbols WHERE file_id = ?)",
                    (file_id,),
                )
                conn.execute("DELETE FROM code_fts WHERE file_id = ?", (file_id,))
                conn.execute("DELETE FROM edges WHERE src_file_id = ?", (file_id,))
                conn.execute("DELETE FROM symbols WHERE file_id = ?", (file_id,))
            else:
                cur = conn.execute(
                    """
                    INSERT INTO files (
                        repo_id, rel_path, language, size_bytes, mtime_ns,
                        sha256, line_count, is_test, module_name
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        repo_id,
                        rel_path,
                        language,
                        size_bytes,
                        mtime_ns,
                        sha256,
                        line_count,
                        int(is_test),
                        module_name,
                    ),
                )
                assert cur.lastrowid is not None
                file_id = int(cur.lastrowid)

            conn.execute(
                "INSERT INTO code_fts (file_id, repo_id, rel_path, language, content) VALUES (?, ?, ?, ?, ?)",
                (file_id, repo_id, rel_path, language, content),
            )
            return file_id

    def delete_file(self, repo_id: str, file_id: int) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM symbols_fts WHERE symbol_id IN (SELECT id FROM symbols WHERE file_id = ?)",
                (file_id,),
            )
            conn.execute("DELETE FROM code_fts WHERE file_id = ?", (file_id,))
            conn.execute("DELETE FROM files WHERE id = ? AND repo_id = ?", (file_id, repo_id))

    # --- Symbols & FTS ---

    def insert_symbols(self, symbols: list[dict[str, Any]]) -> None:
        if not symbols:
            return
        with self.db.transaction() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO symbols (
                    id, repo_id, file_id, name, qualified_name, kind, signature,
                    start_line, end_line, parent_symbol_id, docstring, visibility,
                    is_test, extra_json
                ) VALUES (
                    :id, :repo_id, :file_id, :name, :qualified_name, :kind, :signature,
                    :start_line, :end_line, :parent_symbol_id, :docstring, :visibility,
                    :is_test, :extra_json
                )
                """,
                symbols,
            )
            conn.executemany(
                """
                INSERT INTO symbols_fts (
                    symbol_id, repo_id, name, qualified_name, signature, docstring, rel_path
                ) VALUES (
                    :id, :repo_id, :name, :qualified_name, :signature, :docstring, :rel_path
                )
                """,
                symbols,
            )

    def insert_edges(self, edges: list[dict[str, Any]]) -> None:
        if not edges:
            return
        with self.db.transaction() as conn:
            conn.executemany(
                """
                INSERT INTO edges (
                    repo_id, src_file_id, src_symbol_id, dst_file_id, dst_symbol_id,
                    dst_raw_name, edge_type, confidence, call_line, extra_json
                ) VALUES (
                    :repo_id, :src_file_id, :src_symbol_id, :dst_file_id, :dst_symbol_id,
                    :dst_raw_name, :edge_type, :confidence, :call_line, :extra_json
                )
                """,
                edges,
            )

    def search_symbols_fts(
        self, repo_id: str, query: str, limit: int = 25
    ) -> list[dict[str, Any]]:
        fts_expr = build_fts_query(query, prefix=True)
        if not fts_expr:
            return []
        rows = self.db.conn.execute(
            """
            SELECT s.*, f.rel_path, f.language, f.module_name, bm25(symbols_fts) AS rank
            FROM symbols_fts
            JOIN symbols s ON s.id = symbols_fts.symbol_id
            JOIN files f ON f.id = s.file_id
            WHERE symbols_fts MATCH ? AND symbols_fts.repo_id = ?
            ORDER BY rank
            LIMIT ?
            """,
            (fts_expr, repo_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def search_code_fts(
        self,
        repo_id: str,
        query: str,
        *,
        language: str | None = None,
        path_prefix: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        fts_expr = build_fts_query(query, prefix=True)
        if not fts_expr:
            return []
        sql = """
            SELECT
                f.id AS file_id,
                f.rel_path,
                f.language,
                f.module_name,
                f.is_test,
                snippet(code_fts, 4, '>>>', '<<<', ' ... ', 24) AS snippet,
                bm25(code_fts) AS rank
            FROM code_fts
            JOIN files f ON f.id = code_fts.file_id
            WHERE code_fts MATCH ? AND code_fts.repo_id = ?
        """
        params: list[Any] = [fts_expr, repo_id]
        if language:
            sql += " AND f.language = ?"
            params.append(language)
        if path_prefix:
            sql += " AND f.rel_path LIKE ?"
            params.append(f"{path_prefix.rstrip('/')}%")
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        rows = self.db.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
