"""Core graph traversal queries: symbol lookup, callers/callees, trace, file neighbors, tests."""

from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from graphmaker.repos.walker import decode_source_bytes
from graphmaker.storage.db import Database
from graphmaker.storage.queries import RepoRecord, StorageQueries


def read_file_lines(root_path: str | Path, rel_path: str, start_line: int = 1, end_line: int = 120) -> dict[str, Any]:
    """Read a bounded 1-indexed line slice from a repository file."""
    fpath = Path(root_path) / rel_path
    if not fpath.is_file():
        return {"error": f"File not found on disk: {rel_path}", "rel_path": rel_path}
    text = decode_source_bytes(fpath.read_bytes())
    lines = text.splitlines()
    total = len(lines)
    s = max(1, start_line)
    e = min(total, max(s, end_line))
    numbered = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(s, e + 1))
    return {
        "rel_path": rel_path,
        "abs_path": str(fpath.resolve()),
        "start_line": s,
        "end_line": e,
        "total_lines": total,
        "code": numbered,
    }


def _symbol_brief(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "qualified_name": row["qualified_name"],
        "kind": row["kind"],
        "signature": row["signature"],
        "file": row["rel_path"],
        "language": row["language"],
        "module": row["module_name"],
        "start_line": int(row["start_line"]),
        "end_line": int(row["end_line"]),
        "is_test": bool(row["is_test"]),
    }


class GraphEngine:
    """Queries and graph algorithms over a GraphMaker SQLite database."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.queries = StorageQueries(db)

    # --- Stats & Explorer Overview ---

    def graph_stats(self, repo: RepoRecord, freshness: dict[str, Any] | None = None) -> dict[str, Any]:
        conn = self.db.conn
        lang_rows = conn.execute(
            "SELECT language, COUNT(*) AS cnt FROM files WHERE repo_id = ? GROUP BY language ORDER BY cnt DESC",
            (repo.id,),
        ).fetchall()
        kind_rows = conn.execute(
            "SELECT kind, COUNT(*) AS cnt FROM symbols WHERE repo_id = ? GROUP BY kind ORDER BY cnt DESC",
            (repo.id,),
        ).fetchall()
        edge_rows = conn.execute(
            "SELECT edge_type, confidence, COUNT(*) AS cnt FROM edges WHERE repo_id = ? GROUP BY edge_type, confidence",
            (repo.id,),
        ).fetchall()
        mod_rows = conn.execute(
            "SELECT module_name, COUNT(*) AS files FROM files WHERE repo_id = ? GROUP BY module_name ORDER BY files DESC LIMIT 30",
            (repo.id,),
        ).fetchall()
        total_files = sum(int(r["cnt"]) for r in lang_rows)
        total_symbols = sum(int(r["cnt"]) for r in kind_rows)
        total_edges = sum(int(r["cnt"]) for r in edge_rows)

        edge_summary: dict[str, dict[str, int]] = defaultdict(dict)
        for r in edge_rows:
            edge_summary[r["edge_type"]][r["confidence"]] = int(r["cnt"])

        return {
            "repository_id": repo.id,
            "name": repo.name,
            "source_type": repo.source_type,
            "root_path": repo.root_path,
            "indexed_at": repo.indexed_at,
            "commit_sha": repo.last_commit_sha,
            "branch": repo.branch,
            "totals": {
                "files": total_files,
                "symbols": total_symbols,
                "edges": total_edges,
            },
            "languages": {r["language"]: int(r["cnt"]) for r in lang_rows},
            "symbol_kinds": {r["kind"]: int(r["cnt"]) for r in kind_rows},
            "edges_by_type": dict(edge_summary),
            "modules": [{"module": r["module_name"], "files": int(r["files"])} for r in mod_rows],
            "freshness": freshness,
        }

    def get_graph_slice(
        self,
        repo_id: str,
        *,
        mode: str = "files",
        module: str | None = None,
        language: str | None = None,
        edge_types: list[str] | None = None,
        max_nodes: int = 160,
    ) -> dict[str, Any]:
        """Return a Cytoscape-ready graph slice (file-level or symbol-level) for the Explorer UI."""
        conn = self.db.conn
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []

        if mode == "symbols":
            where = ["s.repo_id = ?", "s.kind NOT IN ('ui_object', 'resource', 'namespace')"]
            params: list[Any] = [repo_id]
            if module:
                where.append("f.module_name = ?")
                params.append(module)
            if language:
                where.append("f.language = ?")
                params.append(language)
            rows = conn.execute(
                f"""
                SELECT s.*, f.rel_path, f.language, f.module_name,
                       (SELECT COUNT(*) FROM edges e WHERE e.dst_symbol_id = s.id OR e.src_symbol_id = s.id) AS deg
                FROM symbols s
                JOIN files f ON f.id = s.file_id
                WHERE {' AND '.join(where)}
                ORDER BY deg DESC, s.kind ASC
                LIMIT ?
                """,
                [*params, max_nodes],
            ).fetchall()
            kept_ids = {r["id"] for r in rows}
            modules_seen: set[str] = set()
            for r in rows:
                mod = r["module_name"] or "(root)"
                modules_seen.add(mod)
                nodes.append(
                    {
                        "id": r["id"],
                        "label": r["name"],
                        "qualified_name": r["qualified_name"],
                        "kind": r["kind"],
                        "language": r["language"],
                        "file": r["rel_path"],
                        "module": mod,
                        "parent": f"mod::{mod}",
                        "start_line": int(r["start_line"]),
                        "degree": int(r["deg"]),
                        "is_test": bool(r["is_test"]),
                    }
                )
            for mod in sorted(modules_seen):
                nodes.append({"id": f"mod::{mod}", "label": mod, "kind": "module", "is_group": True})

            if kept_ids:
                placeholders = ",".join("?" for _ in kept_ids)
                e_where = [
                    "repo_id = ?",
                    f"src_symbol_id IN ({placeholders})",
                    f"dst_symbol_id IN ({placeholders})",
                ]
                e_params: list[Any] = [repo_id, *kept_ids, *kept_ids]
                if edge_types:
                    ep = ",".join("?" for _ in edge_types)
                    e_where.append(f"edge_type IN ({ep})")
                    e_params.extend(edge_types)
                erows = conn.execute(
                    f"""
                    SELECT DISTINCT src_symbol_id, dst_symbol_id, edge_type, confidence
                    FROM edges
                    WHERE {' AND '.join(e_where)}
                    LIMIT 600
                    """,
                    e_params,
                ).fetchall()
                for idx, er in enumerate(erows):
                    if er["src_symbol_id"] != er["dst_symbol_id"]:
                        edges.append(
                            {
                                "id": f"se_{idx}",
                                "source": er["src_symbol_id"],
                                "target": er["dst_symbol_id"],
                                "edge_type": er["edge_type"],
                                "confidence": er["confidence"],
                            }
                        )
            return {"mode": "symbols", "layout": "cose", "nodes": nodes, "edges": edges}

        # Default: file dependency graph
        where = ["f.repo_id = ?"]
        params = [repo_id]
        if module:
            where.append("f.module_name = ?")
            params.append(module)
        if language:
            where.append("f.language = ?")
            params.append(language)
        frows = conn.execute(
            f"""
            SELECT f.*,
                   (SELECT COUNT(*) FROM symbols s WHERE s.file_id = f.id) AS sym_count,
                   (SELECT COUNT(*) FROM edges e WHERE e.src_file_id = f.id OR e.dst_file_id = f.id) AS deg
            FROM files f
            WHERE {' AND '.join(where)}
            ORDER BY deg DESC, sym_count DESC
            LIMIT ?
            """,
            [*params, max_nodes],
        ).fetchall()
        kept_fids = {int(r["id"]) for r in frows}
        modules_seen = set()
        for r in frows:
            mod = r["module_name"] or "(root)"
            modules_seen.add(mod)
            nodes.append(
                {
                    "id": f"file::{r['rel_path']}",
                    "file_id": int(r["id"]),
                    "label": r["rel_path"].rsplit("/", 1)[-1],
                    "file": r["rel_path"],
                    "kind": "file",
                    "language": r["language"],
                    "module": mod,
                    "parent": f"mod::{mod}",
                    "symbol_count": int(r["sym_count"]),
                    "degree": int(r["deg"]),
                    "is_test": bool(r["is_test"]),
                }
            )
        for mod in sorted(modules_seen):
            nodes.append({"id": f"mod::{mod}", "label": mod, "kind": "module", "is_group": True})

        if kept_fids:
            fid_to_node = {int(r["id"]): f"file::{r['rel_path']}" for r in frows}
            placeholders = ",".join("?" for _ in kept_fids)
            e_where = [
                "repo_id = ?",
                f"src_file_id IN ({placeholders})",
                f"dst_file_id IN ({placeholders})",
                "src_file_id != dst_file_id",
            ]
            e_params = [repo_id, *kept_fids, *kept_fids]
            if edge_types:
                ep = ",".join("?" for _ in edge_types)
                e_where.append(f"edge_type IN ({ep})")
                e_params.extend(edge_types)
            erows = conn.execute(
                f"""
                SELECT src_file_id, dst_file_id, edge_type, COUNT(*) AS weight
                FROM edges
                WHERE {' AND '.join(e_where)}
                GROUP BY src_file_id, dst_file_id, edge_type
                LIMIT 800
                """,
                e_params,
            ).fetchall()
            for idx, er in enumerate(erows):
                edges.append(
                    {
                        "id": f"fe_{idx}",
                        "source": fid_to_node[int(er["src_file_id"])],
                        "target": fid_to_node[int(er["dst_file_id"])],
                        "edge_type": er["edge_type"],
                        "weight": int(er["weight"]),
                    }
                )
        return {"mode": "files", "layout": "cose", "nodes": nodes, "edges": edges}

    # --- Symbol resolution ---

    def resolve_symbols(
        self, repo_id: str, query: str, *, allow_semantic: bool = True, limit: int = 10
    ) -> tuple[list[dict[str, Any]], str]:
        """Resolve a symbol query -> (matching symbol dicts, resolved_mode)."""
        q = query.strip()
        conn = self.db.conn
        base_sql = """
            SELECT s.*, f.rel_path, f.language, f.module_name
            FROM symbols s
            JOIN files f ON f.id = s.file_id
        """

        # 1. Direct node ID
        row = conn.execute(f"{base_sql} WHERE s.id = ? AND s.repo_id = ?", (q, repo_id)).fetchone()
        if row:
            return [dict(row)], "exact"

        # 2. path::symbol form
        if "::" in q and ("/" in q.split("::", 1)[0] or "." in q.split("::", 1)[0]):
            path_part, sym_part = q.split("::", 1)
            rows = conn.execute(
                f"{base_sql} WHERE s.repo_id = ? AND (f.rel_path = ? OR f.rel_path LIKE ?) AND (s.qualified_name = ? OR s.name = ?) LIMIT ?",
                (repo_id, path_part, f"%/{path_part}", sym_part, sym_part, limit),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows], "qualified"

        # 3. Exact qualified_name
        rows = conn.execute(
            f"{base_sql} WHERE s.repo_id = ? AND s.qualified_name = ? ORDER BY s.kind ASC LIMIT ?",
            (repo_id, q, limit),
        ).fetchall()
        if rows:
            return [dict(r) for r in rows], "exact"

        # 4. Exact short name or suffix qualified match (e.g., Class::method inside namespace)
        rows = conn.execute(
            f"{base_sql} WHERE s.repo_id = ? AND (s.name = ? OR s.qualified_name LIKE ? OR s.qualified_name LIKE ?) ORDER BY s.kind ASC LIMIT ?",
            (repo_id, q, f"%::{q}", f"%.{q}", limit),
        ).fetchall()
        if rows:
            return [dict(r) for r in rows], "exact"

        # 5. Semantic / FTS5 fallback (honestly tagged as 'semantic')
        if allow_semantic:
            fts_rows = self.queries.search_symbols_fts(repo_id, q, limit=limit)
            if fts_rows:
                return fts_rows, "semantic"

        return [], "not_found"

    def find_symbol(
        self, repo_id: str, query: str, *, kind: str | None = None, limit: int = 25
    ) -> dict[str, Any]:
        conn = self.db.conn
        like = f"%{query.strip()}%"
        where = ["s.repo_id = ?", "(s.name LIKE ? OR s.qualified_name LIKE ?)"]
        params: list[Any] = [repo_id, like, like]
        if kind:
            where.append("s.kind = ?")
            params.append(kind)
        rows = conn.execute(
            f"""
            SELECT s.*, f.rel_path, f.language, f.module_name
            FROM symbols s
            JOIN files f ON f.id = s.file_id
            WHERE {' AND '.join(where)}
            ORDER BY (s.name = ?) DESC, (s.qualified_name = ?) DESC, LENGTH(s.name) ASC
            LIMIT ?
            """,
            [*params, query.strip(), query.strip(), limit],
        ).fetchall()
        items = [_symbol_brief(r) for r in rows]
        if not items:
            fts_hits = self.queries.search_symbols_fts(repo_id, query, limit=limit)
            items = [_symbol_brief(r) for r in fts_hits if not kind or r["kind"] == kind]
            return {"query": query, "resolved": "semantic" if items else "not_found", "count": len(items), "symbols": items}
        return {"query": query, "resolved": "exact", "count": len(items), "symbols": items}

    # --- Callers & Callees ---

    def _callers_for_symbol_row(
        self, repo_id: str, sym: dict[str, Any], *, strict_calls: bool, limit: int
    ) -> dict[str, Any]:
        conn = self.db.conn
        target_ids = [sym["id"]]
        # If symbol is a class/struct/interface, include member callers as Graphify does
        if sym["kind"] in ("class", "struct", "interface", "trait", "widget"):
            member_rows = conn.execute(
                "SELECT id FROM symbols WHERE repo_id = ? AND parent_symbol_id = ?",
                (repo_id, sym["id"]),
            ).fetchall()
            target_ids.extend(r["id"] for r in member_rows)

        placeholders = ",".join("?" for _ in target_ids)
        conf_clause = "AND e.confidence IN ('lsp', 'resolved')" if strict_calls else ""
        rows = conn.execute(
            f"""
            SELECT e.id, e.edge_type, e.confidence, e.call_line, e.dst_symbol_id,
                   e.src_symbol_id, e.src_file_id,
                   sf.rel_path AS caller_file, sf.language AS caller_lang, sf.module_name AS caller_module,
                   ss.name AS caller_name, ss.qualified_name AS caller_qname, ss.kind AS caller_kind,
                   ss.start_line AS caller_start, ss.is_test AS caller_is_test,
                   ds.name AS target_member
            FROM edges e
            JOIN files sf ON sf.id = e.src_file_id
            LEFT JOIN symbols ss ON ss.id = e.src_symbol_id
            LEFT JOIN symbols ds ON ds.id = e.dst_symbol_id
            WHERE e.repo_id = ?
              AND e.dst_symbol_id IN ({placeholders})
              AND e.edge_type IN ('calls', 'inherits', 'implements', 'uses_widget', 'promotes_class', 'qt_connect')
              {conf_clause}
            ORDER BY (e.confidence = 'lsp') DESC, (e.confidence = 'resolved') DESC, sf.rel_path ASC, e.call_line ASC
            LIMIT ?
            """,
            [repo_id, *target_ids, limit * 3],
        ).fetchall()

        grouped: dict[tuple[str | None, str, str], dict[str, Any]] = {}
        self_calls: list[int] = []
        by_member: dict[str, int] = defaultdict(int)
        has_lsp = False

        for r in rows:
            if r["confidence"] == "lsp":
                has_lsp = True
            if r["src_symbol_id"] == sym["id"]:
                if r["call_line"] is not None:
                    self_calls.append(int(r["call_line"]))
                continue
            member_tag = r["target_member"] if r["dst_symbol_id"] != sym["id"] else None
            if member_tag:
                by_member[member_tag] += 1
            key = (r["src_symbol_id"], r["caller_file"], r["edge_type"])
            line = int(r["call_line"]) if r["call_line"] is not None else None
            if key not in grouped:
                grouped[key] = {
                    "caller_id": r["src_symbol_id"] or f"file::{r['caller_file']}",
                    "caller_name": r["caller_qname"] or r["caller_file"],
                    "caller_kind": r["caller_kind"] or "file",
                    "file": r["caller_file"],
                    "module": r["caller_module"],
                    "edge_type": r["edge_type"],
                    "confidence": r["confidence"],
                    "member": member_tag,
                    "is_test": bool(r["caller_is_test"]),
                    "call_site": line,
                    "call_sites": [line] if line is not None else [],
                }
            elif line is not None and line not in grouped[key]["call_sites"]:
                grouped[key]["call_sites"].append(line)

        callers = list(grouped.values())[:limit]
        # Count unresolved raw edges matching this symbol's name for honest coverage reporting
        unres = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM edges
            WHERE repo_id = ? AND dst_symbol_id IS NULL
              AND (dst_raw_name = ? OR dst_raw_name LIKE ? OR dst_raw_name LIKE ?)
            """,
            (repo_id, sym["name"], f"%.{sym['name']}", f"%::{sym['name']}"),
        ).fetchone()
        unres_cnt = int(unres["cnt"]) if unres else 0

        reasons: list[str] = []
        if not has_lsp:
            reasons.append("ast_index_only")
        if unres_cnt > 0:
            reasons.append(f"{unres_cnt}_unresolved_raw_references_with_same_name")
        if len(grouped) > limit:
            reasons.append("truncated_by_limit")

        return {
            "symbol": _symbol_brief(sym),
            "n": len(callers),
            "callers": callers,
            "by_member": dict(by_member),
            "calls_itself": sorted(set(self_calls)),
            "coverage": {
                "status": "lsp_verified" if (has_lsp and unres_cnt == 0) else "partial",
                "reasons": reasons,
                "unresolved_name_matches": unres_cnt,
            },
        }

    def get_callers(
        self, repo_id: str, symbol: str, *, strict_calls: bool = True, limit: int = 25
    ) -> dict[str, Any]:
        matches, resolved = self.resolve_symbols(repo_id, symbol, allow_semantic=False, limit=10)
        if not matches:
            candidates, _ = self.resolve_symbols(repo_id, symbol, allow_semantic=True, limit=5)
            return {
                "query": symbol,
                "resolved": "not_found",
                "matches": [],
                "candidates": [_symbol_brief(c) for c in candidates],
            }
        per_limit = max(5, limit // len(matches))
        answers = [self._callers_for_symbol_row(repo_id, m, strict_calls=strict_calls, limit=per_limit) for m in matches]
        if len(answers) == 1:
            return {"resolved": resolved, **answers[0]}
        return {"query": symbol, "resolved": resolved, "matches": answers}

    def get_callees(
        self, repo_id: str, symbol: str, *, strict_calls: bool = True, limit: int = 25
    ) -> dict[str, Any]:
        matches, resolved = self.resolve_symbols(repo_id, symbol, allow_semantic=False, limit=10)
        if not matches:
            candidates, _ = self.resolve_symbols(repo_id, symbol, allow_semantic=True, limit=5)
            return {
                "query": symbol,
                "resolved": "not_found",
                "callees": [],
                "candidates": [_symbol_brief(c) for c in candidates],
            }
        conn = self.db.conn
        conf_clause = "AND e.confidence IN ('lsp', 'resolved')" if strict_calls else ""
        results: list[dict[str, Any]] = []
        for sym in matches:
            rows = conn.execute(
                f"""
                SELECT e.edge_type, e.confidence, e.call_line, e.dst_raw_name,
                       ds.id AS dst_id, ds.name AS dst_name, ds.qualified_name AS dst_qname,
                       ds.kind AS dst_kind, df.rel_path AS dst_file, ds.start_line AS dst_line
                FROM edges e
                LEFT JOIN symbols ds ON ds.id = e.dst_symbol_id
                LEFT JOIN files df ON df.id = COALESCE(ds.file_id, e.dst_file_id)
                WHERE e.repo_id = ? AND e.src_symbol_id = ?
                  AND e.edge_type IN ('calls', 'inherits', 'implements', 'uses_widget', 'promotes_class', 'qt_connect')
                  {conf_clause}
                ORDER BY e.call_line ASC
                LIMIT ?
                """,
                (repo_id, sym["id"], limit),
            ).fetchall()
            callees = [
                {
                    "id": r["dst_id"],
                    "name": r["dst_qname"] or r["dst_raw_name"],
                    "kind": r["dst_kind"] or "external",
                    "file": r["dst_file"],
                    "line": int(r["dst_line"]) if r["dst_line"] is not None else None,
                    "call_line": int(r["call_line"]) if r["call_line"] is not None else None,
                    "edge_type": r["edge_type"],
                    "confidence": r["confidence"],
                }
                for r in rows
            ]
            results.append({"symbol": _symbol_brief(sym), "n": len(callees), "callees": callees})

        if len(results) == 1:
            return {"resolved": resolved, **results[0]}
        return {"query": symbol, "resolved": resolved, "matches": results}

    # --- Node inspection (with UI graph) ---

    def get_node(
        self, repo: RepoRecord, symbol: str, *, strict_calls: bool = False, limit: int = 12
    ) -> dict[str, Any]:
        matches, resolved = self.resolve_symbols(repo.id, symbol, allow_semantic=True, limit=10)
        if not matches:
            return {"query": symbol, "resolved": "not_found", "matches": []}

        primary = matches[0]
        source_info = read_file_lines(
            repo.root_path,
            primary["rel_path"],
            start_line=int(primary["start_line"]),
            end_line=min(int(primary["end_line"]), int(primary["start_line"]) + 150),
        )
        callers_info = self._callers_for_symbol_row(repo.id, primary, strict_calls=strict_calls, limit=limit)
        callees_info = self.get_callees(repo.id, primary["id"], strict_calls=strict_calls, limit=limit)

        # Subtypes / implementers
        impl_rows = self.db.conn.execute(
            """
            SELECT s.*, f.rel_path, f.language, f.module_name, e.edge_type
            FROM edges e
            JOIN symbols s ON s.id = e.src_symbol_id
            JOIN files f ON f.id = s.file_id
            WHERE e.repo_id = ? AND e.dst_symbol_id = ? AND e.edge_type IN ('inherits', 'implements', 'promotes_class')
            LIMIT ?
            """,
            (repo.id, primary["id"], limit),
        ).fetchall()

        # Build concentric ego-graph for UI
        g_nodes: dict[str, dict[str, Any]] = {
            primary["id"]: {
                "id": primary["id"],
                "label": primary["name"],
                "qualified_name": primary["qualified_name"],
                "kind": primary["kind"],
                "file": primary["rel_path"],
                "language": primary["language"],
                "start_line": int(primary["start_line"]),
                "role": "focus",
                "depth": 0,
            }
        }
        g_edges: list[dict[str, Any]] = []
        for idx, c in enumerate(callers_info["callers"]):
            cid = c["caller_id"]
            g_nodes.setdefault(
                cid,
                {
                    "id": cid,
                    "label": c["caller_name"].rsplit("::", 1)[-1].rsplit(".", 1)[-1],
                    "qualified_name": c["caller_name"],
                    "kind": c["caller_kind"],
                    "file": c["file"],
                    "role": "caller",
                    "depth": 1,
                },
            )
            g_edges.append(
                {
                    "id": f"in_{idx}",
                    "source": cid,
                    "target": primary["id"],
                    "edge_type": c["edge_type"],
                    "confidence": c["confidence"],
                }
            )
        for idx, ce in enumerate(callees_info.get("callees", [])):
            tid = ce["id"] or f"ext::{ce['name']}"
            g_nodes.setdefault(
                tid,
                {
                    "id": tid,
                    "label": ce["name"].rsplit("::", 1)[-1].rsplit(".", 1)[-1],
                    "qualified_name": ce["name"],
                    "kind": ce["kind"],
                    "file": ce["file"] or "",
                    "role": "callee",
                    "depth": 1,
                },
            )
            g_edges.append(
                {
                    "id": f"out_{idx}",
                    "source": primary["id"],
                    "target": tid,
                    "edge_type": ce["edge_type"],
                    "confidence": ce["confidence"],
                }
            )

        return {
            "repository_id": repo.id,
            "query": symbol,
            "resolved": resolved,
            "symbol": _symbol_brief(primary),
            "source": source_info.get("code", ""),
            "abs_path": source_info.get("abs_path", ""),
            "callers": callers_info["callers"],
            "callees": callees_info.get("callees", []),
            "implementers": [_symbol_brief(r) for r in impl_rows],
            "other_matches": [_symbol_brief(m) for m in matches[1:]],
            "coverage": callers_info["coverage"],
            "graph": {
                "mode": "node",
                "layout": "concentric",
                "focus_id": primary["id"],
                "nodes": list(g_nodes.values()),
                "edges": g_edges,
            },
        }

    # --- Directed call trace (k-shortest paths) ---

    def trace_calls(
        self,
        repo_id: str,
        src: str,
        tgt: str,
        *,
        k_paths: int = 3,
        max_depth: int = 8,
        strict_calls: bool = True,
    ) -> dict[str, Any]:
        src_matches, src_res = self.resolve_symbols(repo_id, src, allow_semantic=True, limit=5)
        tgt_matches, tgt_res = self.resolve_symbols(repo_id, tgt, allow_semantic=True, limit=5)
        if not src_matches or not tgt_matches:
            return {
                "repository_id": repo_id,
                "resolved": {"src": src_res, "tgt": tgt_res},
                "paths": [],
                "src_candidates": [_symbol_brief(m) for m in src_matches],
                "tgt_candidates": [_symbol_brief(m) for m in tgt_matches],
            }

        src_ids = {m["id"] for m in src_matches}
        tgt_ids = {m["id"] for m in tgt_matches}

        conf_clause = "AND confidence IN ('lsp', 'resolved')" if strict_calls else ""
        erows = self.db.conn.execute(
            f"""
            SELECT src_symbol_id, dst_symbol_id, edge_type, confidence, call_line
            FROM edges
            WHERE repo_id = ? AND src_symbol_id IS NOT NULL AND dst_symbol_id IS NOT NULL
              AND edge_type IN ('calls', 'qt_connect', 'uses_widget', 'promotes_class')
              {conf_clause}
            """,
            (repo_id,),
        ).fetchall()

        adj: dict[str, list[tuple[str, str, int | None]]] = defaultdict(list)
        for r in erows:
            adj[r["src_symbol_id"]].append((r["dst_symbol_id"], r["edge_type"], r["call_line"]))

        # BFS collecting up to k_paths simple paths
        found_paths: list[list[tuple[str, str | None, int | None]]] = []
        queue: deque[list[tuple[str, str | None, int | None]]] = deque(
            [[(sid, None, None)] for sid in src_ids]
        )
        visited_depth: dict[str, int] = {sid: 0 for sid in src_ids}

        while queue and len(found_paths) < k_paths:
            path = queue.popleft()
            cur = path[-1][0]
            if len(path) - 1 >= max_depth:
                continue
            path_nodes = {p[0] for p in path}
            for nxt, etype, cline in adj.get(cur, []):
                if nxt in path_nodes:
                    continue
                new_path = [*path, (nxt, etype, cline)]
                if nxt in tgt_ids:
                    found_paths.append(new_path)
                    if len(found_paths) >= k_paths:
                        break
                    continue
                # Allow revisiting at equal shortest depth to uncover alternative paths
                if visited_depth.get(nxt, 999) >= len(new_path):
                    visited_depth[nxt] = len(new_path)
                    queue.append(new_path)

        # Hydrate symbol details for all nodes appearing in found paths
        node_ids = {step[0] for p in found_paths for step in p}
        sym_map: dict[str, dict[str, Any]] = {}
        if node_ids:
            ph = ",".join("?" for _ in node_ids)
            srows = self.db.conn.execute(
                f"""
                SELECT s.*, f.rel_path, f.language, f.module_name
                FROM symbols s JOIN files f ON f.id = s.file_id
                WHERE s.id IN ({ph})
                """,
                list(node_ids),
            ).fetchall()
            sym_map = {r["id"]: _symbol_brief(r) for r in srows}

        formatted_paths: list[list[dict[str, Any]]] = []
        g_nodes: dict[str, dict[str, Any]] = {}
        g_edges: list[dict[str, Any]] = []
        seen_ge: set[tuple[str, str]] = set()

        for p in found_paths:
            steps: list[dict[str, Any]] = []
            for idx, (sid, etype, cline) in enumerate(p):
                info = sym_map.get(sid, {"id": sid, "name": sid, "qualified_name": sid, "file": "", "kind": "symbol"})
                steps.append({**info, "via_edge": etype, "call_line": cline})
                g_nodes.setdefault(
                    sid,
                    {
                        "id": sid,
                        "label": info["name"],
                        "qualified_name": info["qualified_name"],
                        "kind": info["kind"],
                        "file": info["file"],
                        "role": "source" if sid in src_ids else ("target" if sid in tgt_ids else "hop"),
                        "depth": idx,
                    },
                )
                if idx > 0:
                    prev_id = p[idx - 1][0]
                    if (prev_id, sid) not in seen_ge:
                        seen_ge.add((prev_id, sid))
                        g_edges.append(
                            {
                                "id": f"tr_{len(g_edges)}",
                                "source": prev_id,
                                "target": sid,
                                "edge_type": etype or "calls",
                                "call_line": cline,
                            }
                        )
            formatted_paths.append(steps)

        return {
            "repository_id": repo_id,
            "src": _symbol_brief(src_matches[0]),
            "tgt": _symbol_brief(tgt_matches[0]),
            "resolved": {"src": src_res, "tgt": tgt_res},
            "path_count": len(formatted_paths),
            "paths": formatted_paths,
            "graph": {
                "mode": "trace",
                "layout": "breadthfirst",
                "focus_id": src_matches[0]["id"],
                "nodes": list(g_nodes.values()),
                "edges": g_edges,
            },
        }

    # --- File neighbors & imports/exports ---

    def _resolve_file(self, repo_id: str, file_path: str) -> dict[str, Any] | None:
        cleaned = file_path.strip().replace("\\", "/")
        row = self.db.conn.execute(
            "SELECT * FROM files WHERE repo_id = ? AND (rel_path = ? OR rel_path LIKE ?) ORDER BY LENGTH(rel_path) ASC LIMIT 1",
            (repo_id, cleaned, f"%/{cleaned}"),
        ).fetchone()
        return dict(row) if row else None

    def file_neighbors(
        self, repo_id: str, file_path: str, *, symbols_only: bool = False, limit: int = 50
    ) -> dict[str, Any]:
        finfo = self._resolve_file(repo_id, file_path)
        if not finfo:
            return {"repository_id": repo_id, "file": file_path, "error": f"File not indexed: {file_path}"}

        conn = self.db.conn
        fid = int(finfo["id"])

        sym_rows = conn.execute(
            """
            SELECT s.*, f.rel_path, f.language, f.module_name
            FROM symbols s JOIN files f ON f.id = s.file_id
            WHERE s.file_id = ?
            ORDER BY s.start_line ASC
            """,
            (fid,),
        ).fetchall()
        symbols = [_symbol_brief(r) for r in sym_rows]
        if symbols_only:
            return {
                "repository_id": repo_id,
                "file": finfo["rel_path"],
                "language": finfo["language"],
                "module": finfo["module_name"],
                "symbol_count": len(symbols),
                "symbols": symbols,
            }

        # Outgoing file dependencies
        out_rows = conn.execute(
            """
            SELECT DISTINCT df.rel_path, df.language, df.module_name, e.edge_type, e.dst_raw_name, e.confidence
            FROM edges e
            LEFT JOIN files df ON df.id = e.dst_file_id
            WHERE e.repo_id = ? AND e.src_file_id = ?
              AND e.edge_type IN ('includes', 'imports', 'project_ref', 'uses_widget', 'promotes_class')
              AND (e.dst_file_id IS NULL OR e.dst_file_id != ?)
            ORDER BY (df.rel_path IS NULL) ASC, df.rel_path ASC, e.dst_raw_name ASC
            LIMIT ?
            """,
            (repo_id, fid, fid, limit),
        ).fetchall()

        # Incoming dependents
        in_rows = conn.execute(
            """
            SELECT DISTINCT sf.rel_path, sf.language, sf.module_name, e.edge_type, e.confidence
            FROM edges e
            JOIN files sf ON sf.id = e.src_file_id
            WHERE e.repo_id = ? AND e.dst_file_id = ? AND e.src_file_id != ?
            ORDER BY sf.rel_path ASC
            LIMIT ?
            """,
            (repo_id, fid, fid, limit),
        ).fetchall()

        dependencies = [
            {
                "file": r["rel_path"],
                "raw": r["dst_raw_name"],
                "language": r["language"],
                "module": r["module_name"],
                "edge_type": r["edge_type"],
                "external": r["rel_path"] is None,
            }
            for r in out_rows
        ]
        dependents = [
            {
                "file": r["rel_path"],
                "language": r["language"],
                "module": r["module_name"],
                "edge_type": r["edge_type"],
                "confidence": r["confidence"],
            }
            for r in in_rows
        ]

        # Graph payload for UI
        focus_id = f"file::{finfo['rel_path']}"
        g_nodes: dict[str, dict[str, Any]] = {
            focus_id: {
                "id": focus_id,
                "label": finfo["rel_path"].rsplit("/", 1)[-1],
                "file": finfo["rel_path"],
                "kind": "file",
                "language": finfo["language"],
                "module": finfo["module_name"],
                "role": "focus",
                "depth": 0,
            }
        }
        g_edges: list[dict[str, Any]] = []
        for idx, dep in enumerate(dependencies):
            if not dep["file"]:
                continue
            nid = f"file::{dep['file']}"
            g_nodes.setdefault(
                nid,
                {
                    "id": nid,
                    "label": dep["file"].rsplit("/", 1)[-1],
                    "file": dep["file"],
                    "kind": "file",
                    "language": dep["language"] or "",
                    "module": dep["module"] or "",
                    "role": "dependency",
                    "depth": 1,
                },
            )
            g_edges.append({"id": f"dep_{idx}", "source": focus_id, "target": nid, "edge_type": dep["edge_type"]})

        for idx, dpt in enumerate(dependents):
            nid = f"file::{dpt['file']}"
            g_nodes.setdefault(
                nid,
                {
                    "id": nid,
                    "label": dpt["file"].rsplit("/", 1)[-1],
                    "file": dpt["file"],
                    "kind": "file",
                    "language": dpt["language"] or "",
                    "module": dpt["module"] or "",
                    "role": "dependent",
                    "depth": 1,
                },
            )
            g_edges.append({"id": f"dpt_{idx}", "source": nid, "target": focus_id, "edge_type": dpt["edge_type"]})

        return {
            "repository_id": repo_id,
            "file": finfo["rel_path"],
            "language": finfo["language"],
            "module": finfo["module_name"],
            "dependencies": dependencies,
            "dependents": dependents,
            "symbols": symbols[:40],
            "graph": {
                "mode": "neighbors",
                "layout": "concentric",
                "focus_id": focus_id,
                "nodes": list(g_nodes.values()),
                "edges": g_edges,
            },
        }

    # --- Linked tests ---

    def tests_for(self, repo_id: str, target: str, *, limit: int = 30) -> dict[str, Any]:
        conn = self.db.conn
        # Try as file first, then as symbol
        finfo = self._resolve_file(repo_id, target)
        if finfo:
            rows = conn.execute(
                """
                SELECT DISTINCT tf.rel_path AS test_file, ts.id AS test_symbol_id,
                       ts.qualified_name AS test_symbol, e.confidence, e.call_line
                FROM edges e
                JOIN files tf ON tf.id = e.src_file_id
                LEFT JOIN symbols ts ON ts.id = e.src_symbol_id
                WHERE e.repo_id = ? AND e.edge_type = 'tests' AND e.dst_file_id = ?
                ORDER BY (e.confidence = 'resolved') DESC, tf.rel_path ASC
                LIMIT ?
                """,
                (repo_id, int(finfo["id"]), limit),
            ).fetchall()
            tests = [dict(r) for r in rows]
            return {"repository_id": repo_id, "target": finfo["rel_path"], "target_kind": "file", "count": len(tests), "tests": tests}

        matches, resolved = self.resolve_symbols(repo_id, target, allow_semantic=False, limit=5)
        if not matches:
            return {"repository_id": repo_id, "target": target, "resolved": "not_found", "count": 0, "tests": []}

        sym_ids = [m["id"] for m in matches]
        file_ids = list({int(m["file_id"]) for m in matches})
        sph = ",".join("?" for _ in sym_ids)
        fph = ",".join("?" for _ in file_ids)
        rows = conn.execute(
            f"""
            SELECT DISTINCT tf.rel_path AS test_file, ts.id AS test_symbol_id,
                   ts.qualified_name AS test_symbol, e.confidence, e.call_line
            FROM edges e
            JOIN files tf ON tf.id = e.src_file_id
            LEFT JOIN symbols ts ON ts.id = e.src_symbol_id
            WHERE e.repo_id = ? AND e.edge_type = 'tests'
              AND (e.dst_symbol_id IN ({sph}) OR e.dst_file_id IN ({fph}))
            ORDER BY (e.confidence = 'resolved') DESC, tf.rel_path ASC
            LIMIT ?
            """,
            [repo_id, *sym_ids, *file_ids, limit],
        ).fetchall()
        tests = [dict(r) for r in rows]
        return {
            "repository_id": repo_id,
            "target": matches[0]["qualified_name"],
            "target_kind": "symbol",
            "resolved": resolved,
            "count": len(tests),
            "tests": tests,
        }
