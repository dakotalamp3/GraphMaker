"""FTS5 BM25 + graph-centrality ranking for search_code, rank_files, and query_graph."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from graphmaker.graph.traversal import GraphEngine, _symbol_brief, read_file_lines
from graphmaker.storage.queries import RepoRecord, build_fts_or_query


def search_code(
    engine: GraphEngine,
    repo_id: str,
    query: str,
    *,
    language: str | None = None,
    path_prefix: str | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    hits = engine.queries.search_code_fts(
        repo_id, query, language=language, path_prefix=path_prefix, limit=limit
    )
    return {
        "repository_id": repo_id,
        "query": query,
        "count": len(hits),
        "results": hits,
    }


def rank_files(
    engine: GraphEngine,
    repo_id: str,
    question: str,
    *,
    paths: list[str] | None = None,
    limit: int = 15,
) -> dict[str, Any]:
    """Rank repository files most relevant to a question using FTS5 BM25 + graph degree."""
    conn = engine.db.conn
    fts_expr = build_fts_or_query(question, prefix=True)
    scores: dict[int, float] = defaultdict(float)
    reasons: dict[int, list[str]] = defaultdict(list)

    if fts_expr:
        # 1. Symbol name / docstring matches (weighted higher)
        srows = conn.execute(
            """
            SELECT s.file_id, s.name, bm25(symbols_fts) AS rank
            FROM symbols_fts
            JOIN symbols s ON s.id = symbols_fts.symbol_id
            WHERE symbols_fts MATCH ? AND symbols_fts.repo_id = ?
            ORDER BY rank
            LIMIT 80
            """,
            (fts_expr, repo_id),
        ).fetchall()
        for r in srows:
            fid = int(r["file_id"])
            scores[fid] += max(0.5, -float(r["rank"])) * 2.0
            if len(reasons[fid]) < 4:
                reasons[fid].append(f"symbol:{r['name']}")

        # 2. Code content matches
        crows = conn.execute(
            """
            SELECT file_id, bm25(code_fts) AS rank
            FROM code_fts
            WHERE code_fts MATCH ? AND repo_id = ?
            ORDER BY rank
            LIMIT 80
            """,
            (fts_expr, repo_id),
        ).fetchall()
        for r in crows:
            fid = int(r["file_id"])
            scores[fid] += max(0.3, -float(r["rank"]))

    if not scores:
        return {"repository_id": repo_id, "question": question, "count": 0, "files": []}

    # 3. Graph centrality bonus + neighbor boost from provided task `paths`
    fids = list(scores.keys())
    ph = ",".join("?" for _ in fids)
    frows = conn.execute(
        f"""
        SELECT f.id, f.rel_path, f.language, f.module_name, f.is_test,
               (SELECT COUNT(*) FROM edges e WHERE e.dst_file_id = f.id) AS in_deg
        FROM files f
        WHERE f.id IN ({ph})
        """,
        fids,
    ).fetchall()

    norm_hint_paths = {p.strip().replace("\\", "/") for p in (paths or []) if p.strip()}
    ranked: list[dict[str, Any]] = []
    for r in frows:
        fid = int(r["id"])
        s = scores[fid]
        in_deg = int(r["in_deg"])
        s += min(in_deg, 20) * 0.15
        if r["is_test"]:
            s *= 0.65  # slightly deprioritize tests when answering architecture questions
        if norm_hint_paths and any(r["rel_path"].endswith(h) or h.endswith(r["rel_path"]) for h in norm_hint_paths):
            s += 3.0
        ranked.append(
            {
                "file": r["rel_path"],
                "language": r["language"],
                "module": r["module_name"],
                "is_test": bool(r["is_test"]),
                "in_degree": in_deg,
                "score": round(s, 3),
                "matched_symbols": reasons.get(fid, []),
            }
        )

    ranked.sort(key=lambda x: x["score"], reverse=True)
    top = ranked[:limit]
    return {"repository_id": repo_id, "question": question, "count": len(top), "files": top}


def query_graph(
    engine: GraphEngine,
    repo: RepoRecord,
    question: str,
    *,
    budget: int = 5000,
    k: int = 8,
    skeleton: bool = False,
    paths: list[str] | None = None,
) -> dict[str, Any]:
    """Answer a codebase question by retrieving top matching symbols + graph neighbors within token budget."""
    budget = max(500, min(50000, budget))
    char_budget = budget * 4  # ~4 chars per token heuristic
    conn = engine.db.conn

    fts_expr = build_fts_or_query(question, prefix=True)
    seed_syms: list[dict[str, Any]] = []
    if fts_expr:
        rows = conn.execute(
            """
            SELECT s.*, f.rel_path, f.language, f.module_name, bm25(symbols_fts) AS rank
            FROM symbols_fts
            JOIN symbols s ON s.id = symbols_fts.symbol_id
            JOIN files f ON f.id = s.file_id
            WHERE symbols_fts MATCH ? AND symbols_fts.repo_id = ?
            ORDER BY rank
            LIMIT ?
            """,
            (fts_expr, repo.id, k),
        ).fetchall()
        seed_syms = [dict(r) for r in rows]

    # Supplement from top-ranked files if symbol hits are sparse
    top_files = rank_files(engine, repo.id, question, paths=paths, limit=8)["files"]
    if len(seed_syms) < k and top_files:
        seen_ids = {s["id"] for s in seed_syms}
        for tf in top_files:
            if len(seed_syms) >= k:
                break
            extra_rows = conn.execute(
                """
                SELECT s.*, f.rel_path, f.language, f.module_name
                FROM symbols s JOIN files f ON f.id = s.file_id
                WHERE s.repo_id = ? AND f.rel_path = ? AND s.kind NOT IN ('ui_object', 'resource')
                ORDER BY (s.kind IN ('class', 'struct', 'interface', 'function')) DESC, s.start_line ASC
                LIMIT 3
                """,
                (repo.id, tf["file"]),
            ).fetchall()
            for r in extra_rows:
                if r["id"] not in seen_ids and len(seed_syms) < k:
                    seen_ids.add(r["id"])
                    seed_syms.append(dict(r))

    # Expand 1-hop neighbors for the top 3 seeds
    neighbor_ids: list[str] = []
    seen = {s["id"] for s in seed_syms}
    for s in seed_syms[:3]:
        erows = conn.execute(
            """
            SELECT dst_symbol_id AS nid FROM edges
            WHERE repo_id = ? AND src_symbol_id = ? AND dst_symbol_id IS NOT NULL AND confidence IN ('lsp', 'resolved')
            UNION
            SELECT src_symbol_id AS nid FROM edges
            WHERE repo_id = ? AND dst_symbol_id = ? AND src_symbol_id IS NOT NULL AND confidence IN ('lsp', 'resolved')
            LIMIT 4
            """,
            (repo.id, s["id"], repo.id, s["id"]),
        ).fetchall()
        for er in erows:
            nid = er["nid"]
            if nid and nid not in seen:
                seen.add(nid)
                neighbor_ids.append(nid)

    neighbor_syms: list[dict[str, Any]] = []
    if neighbor_ids:
        ph = ",".join("?" for _ in neighbor_ids)
        nrows = conn.execute(
            f"""
            SELECT s.*, f.rel_path, f.language, f.module_name
            FROM symbols s JOIN files f ON f.id = s.file_id
            WHERE s.id IN ({ph})
            """,
            neighbor_ids,
        ).fetchall()
        neighbor_syms = [dict(r) for r in nrows]

    items: list[dict[str, Any]] = []
    used_chars = 0
    for role, slist in (("seed", seed_syms), ("neighbor", neighbor_syms)):
        for s in slist:
            brief = _symbol_brief(s)
            if skeleton:
                snippet = s["signature"]
            else:
                src = read_file_lines(
                    repo.root_path,
                    s["rel_path"],
                    start_line=int(s["start_line"]),
                    end_line=min(int(s["end_line"]), int(s["start_line"]) + 80),
                )
                snippet = src.get("code", s["signature"])
            if used_chars + len(snippet) > char_budget and items:
                break
            used_chars += len(snippet)
            items.append({**brief, "role": role, "code": snippet})

    return {
        "repository_id": repo.id,
        "question": question,
        "skeleton": skeleton,
        "approx_tokens": used_chars // 4,
        "top_files": top_files[:6],
        "matches": items,
    }
