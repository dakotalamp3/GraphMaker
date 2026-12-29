"""Comprehensive Graphify-style explore_code (intent: explore | change)."""

from __future__ import annotations

from typing import Any

from graphmaker.graph.search import query_graph
from graphmaker.graph.traversal import GraphEngine, _symbol_brief, read_file_lines
from graphmaker.storage.queries import RepoRecord


def explore_code(
    engine: GraphEngine,
    repo: RepoRecord,
    *,
    symbols: list[str] | None = None,
    files: list[str] | None = None,
    question: str | None = None,
    intent: str = "explore",
    limit: int = 20,
) -> dict[str, Any]:
    """Inspect symbols, files, or a code area; with intent='change', add external callers, siblings, and tests."""
    conn = engine.db.conn
    edited_files = {f.strip().replace("\\", "/") for f in (files or []) if f.strip()}
    target_syms: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    # 1. Explicit symbols
    for sq in (symbols or [])[:8]:
        matches, _ = engine.resolve_symbols(repo.id, sq, allow_semantic=True, limit=4)
        for m in matches:
            if m["id"] not in seen_ids:
                seen_ids.add(m["id"])
                target_syms.append(m)

    # 2. Symbols from explicit files
    for fp in edited_files:
        finfo = engine._resolve_file(repo.id, fp)
        if not finfo:
            continue
        srows = conn.execute(
            """
            SELECT s.*, f.rel_path, f.language, f.module_name
            FROM symbols s JOIN files f ON f.id = s.file_id
            WHERE s.file_id = ? AND s.kind NOT IN ('ui_object', 'resource')
            ORDER BY s.start_line ASC LIMIT 8
            """,
            (int(finfo["id"]),),
        ).fetchall()
        for r in srows:
            if r["id"] not in seen_ids:
                seen_ids.add(r["id"])
                target_syms.append(dict(r))

    # 3. Question-driven seeds
    if question and not target_syms:
        qg = query_graph(engine, repo, question, k=6, skeleton=True)
        for m in qg["matches"]:
            if m["id"] not in seen_ids:
                resolved_list, _ = engine.resolve_symbols(repo.id, m["id"], allow_semantic=False, limit=1)
                if resolved_list:
                    seen_ids.add(m["id"])
                    target_syms.append(resolved_list[0])

    if not edited_files:
        edited_files = {s["rel_path"] for s in target_syms}

    entries: list[dict[str, Any]] = []
    for sym in target_syms[:8]:
        src_info = read_file_lines(
            repo.root_path,
            sym["rel_path"],
            start_line=int(sym["start_line"]),
            end_line=min(int(sym["end_line"]), int(sym["start_line"]) + 80),
        )
        callers_data = engine._callers_for_symbol_row(repo.id, sym, strict_calls=False, limit=limit)
        callers = callers_data["callers"]

        item: dict[str, Any] = {
            "symbol": _symbol_brief(sym),
            "source": src_info.get("code", ""),
            "callers": callers,
            "coverage": callers_data["coverage"],
        }

        if intent == "change":
            external_callers = [c for c in callers if c["file"] not in edited_files]
            # Sibling implementations (same short name in other files)
            sib_rows = conn.execute(
                """
                SELECT s.*, f.rel_path, f.language, f.module_name
                FROM symbols s JOIN files f ON f.id = s.file_id
                WHERE s.repo_id = ? AND s.name = ? AND s.id != ? AND f.rel_path != ?
                LIMIT 10
                """,
                (repo.id, sym["name"], sym["id"], sym["rel_path"]),
            ).fetchall()
            linked_tests = engine.tests_for(repo.id, sym["id"], limit=15)["tests"]
            item["external_callers"] = external_callers
            item["sibling_implementations"] = [_symbol_brief(r) for r in sib_rows]
            item["linked_tests"] = linked_tests

        entries.append(item)

    return {
        "repository_id": repo.id,
        "intent": intent,
        "edited_files": sorted(edited_files),
        "count": len(entries),
        "entries": entries,
    }
