"""Incremental indexing pipeline: walk -> parse -> store -> resolve -> link tests."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from graphmaker.config import GraphMakerConfig
from graphmaker.indexer.resolver import resolve_repo_edges
from graphmaker.indexer.test_linker import link_tests
from graphmaker.parsers import parse_source
from graphmaker.repos.manager import RepoManager, detect_git_info
from graphmaker.repos.walker import walk_repository
from graphmaker.storage.db import Database
from graphmaker.storage.queries import StorageQueries


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class IndexerPipeline:
    """Orchestrates incremental indexing for local folders and Git repositories."""

    def __init__(self, config: GraphMakerConfig, db: Database) -> None:
        self.config = config
        self.db = db
        self.queries = StorageQueries(db)
        self.repo_manager = RepoManager(config, self.queries)

    def index_repository(
        self,
        source: str,
        *,
        name: str | None = None,
        branch: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Register (or update) and incrementally index a repository."""
        t0 = time.perf_counter()
        repo = self.repo_manager.register_or_update(source, name=name, branch=branch)
        root = Path(repo.root_path)

        existing_files = self.queries.list_files(repo.id)
        existing_map = {f.rel_path: f for f in existing_files}
        existing_mtimes = (
            None
            if force
            else {
                f.rel_path: (f.mtime_ns, f.size_bytes, f.sha256)
                for f in existing_files
            }
        )

        changed_files, seen_paths = walk_repository(
            root,
            ignore_dirs=self.config.ignore_dirs,
            ignore_extensions=self.config.ignore_extensions,
            max_file_size_bytes=self.config.max_file_size_bytes,
            existing_mtimes=existing_mtimes,
        )

        # Remove deleted files from DB + FTS
        deleted_paths = [rp for rp in existing_map if rp not in seen_paths]
        for rp in deleted_paths:
            self.queries.delete_file(repo.id, existing_map[rp].id)

        symbols_added = 0
        edges_added = 0

        # Parse and store changed/new files
        for sf in changed_files:
            file_id = self.queries.upsert_file(
                repo_id=repo.id,
                rel_path=sf.rel_path,
                language=sf.language,
                size_bytes=sf.size_bytes,
                mtime_ns=sf.mtime_ns,
                sha256=sf.sha256,
                line_count=sf.line_count,
                is_test=sf.is_test,
                module_name=sf.module_name,
                content=sf.text,
            )
            parsed = parse_source(sf.rel_path, sf.language, sf.text)

            # Build deterministic symbol IDs (handle C++ overloads via line suffix)
            qname_to_id: dict[str, str] = {}
            used_ids: set[str] = set()
            sym_rows: list[dict[str, Any]] = []

            for s in parsed.symbols:
                base_id = f"{repo.id}::{sf.rel_path}::{s.qualified_name}"
                sym_id = base_id
                if sym_id in used_ids:
                    sym_id = f"{base_id}#L{s.start_line}"
                used_ids.add(sym_id)
                is_decl_only = bool(s.extra.get("declaration_only"))
                if s.qualified_name not in qname_to_id or not is_decl_only:
                    qname_to_id[s.qualified_name] = sym_id

                sym_rows.append(
                    {
                        "id": sym_id,
                        "repo_id": repo.id,
                        "file_id": file_id,
                        "name": s.name,
                        "qualified_name": s.qualified_name,
                        "kind": s.kind,
                        "signature": s.signature,
                        "start_line": s.start_line,
                        "end_line": s.end_line,
                        "parent_symbol_id": None,  # linked below once all IDs exist
                        "docstring": s.docstring,
                        "visibility": s.visibility,
                        "is_test": int(s.is_test or sf.is_test),
                        "extra_json": json.dumps(s.extra, ensure_ascii=False),
                        "rel_path": sf.rel_path,
                        "_parent_qname": s.parent_qname,
                    }
                )

            for row in sym_rows:
                pq = row.pop("_parent_qname")
                if pq and pq in qname_to_id:
                    row["parent_symbol_id"] = qname_to_id[pq]

            self.queries.insert_symbols(sym_rows)
            symbols_added += len(sym_rows)

            edge_rows: list[dict[str, Any]] = []
            for e in parsed.edges:
                src_sid = qname_to_id.get(e.src_qname) if e.src_qname else None
                edge_rows.append(
                    {
                        "repo_id": repo.id,
                        "src_file_id": file_id,
                        "src_symbol_id": src_sid,
                        "dst_file_id": None,
                        "dst_symbol_id": None,
                        "dst_raw_name": e.dst_raw_name,
                        "edge_type": e.edge_type,
                        "confidence": e.confidence,
                        "call_line": e.call_line,
                        "extra_json": json.dumps(e.extra, ensure_ascii=False),
                    }
                )
            self.queries.insert_edges(edge_rows)
            edges_added += len(edge_rows)

        # Resolve cross-file edges and test links whenever anything changed or forced
        resolve_stats = {"resolved_file_edges": 0, "resolved_symbol_edges": 0, "inferred_symbol_edges": 0}
        test_links = 0
        if changed_files or deleted_paths or force:
            resolve_stats = resolve_repo_edges(self.db, repo.id)
            test_links = link_tests(self.db, repo.id)

        commit_sha, active_branch, _ = detect_git_info(root)
        self.queries.update_repository_index_meta(
            repo.id,
            indexed_at=_now_iso(),
            last_commit_sha=commit_sha,
            branch=active_branch,
        )

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        summary_list = [r for r in self.queries.list_repositories() if r["id"] == repo.id]
        totals = summary_list[0] if summary_list else {}

        return {
            "repository_id": repo.id,
            "name": repo.name,
            "source_type": repo.source_type,
            "root_path": repo.root_path,
            "commit_sha": commit_sha,
            "branch": active_branch,
            "indexed_files": len(changed_files),
            "deleted_files": len(deleted_paths),
            "skipped_unchanged_files": len(seen_paths) - len(changed_files),
            "total_files": totals.get("file_count", len(seen_paths)),
            "total_symbols": totals.get("symbol_count", symbols_added),
            "total_edges": totals.get("edge_count", edges_added),
            "test_links": test_links,
            "resolution": resolve_stats,
            "elapsed_ms": elapsed_ms,
        }
