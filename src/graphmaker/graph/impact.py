"""Multi-hop change impact fanout and test-coverage risk ranking."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from graphmaker.graph.traversal import GraphEngine, _symbol_brief


def analyze_impact(
    engine: GraphEngine,
    repo_id: str,
    target: str,
    *,
    depth: int = 2,
    include_risk: bool = True,
    limit: int = 60,
    strict_calls: bool = False,
) -> dict[str, Any]:
    """Compute bounded 1..3-hop change impact fanout with static test-coverage risk."""
    depth = max(1, min(3, depth))
    conn = engine.db.conn

    # Target may be a symbol OR a file path
    matches, resolved = engine.resolve_symbols(repo_id, target, allow_semantic=False, limit=8)
    seed_syms: list[dict[str, Any]] = []

    if matches:
        seed_syms = matches
    else:
        finfo = engine._resolve_file(repo_id, target)
        if finfo:
            resolved = "file"
            srows = conn.execute(
                """
                SELECT s.*, f.rel_path, f.language, f.module_name
                FROM symbols s JOIN files f ON f.id = s.file_id
                WHERE s.file_id = ? AND s.kind NOT IN ('ui_object', 'resource')
                LIMIT 12
                """,
                (int(finfo["id"]),),
            ).fetchall()
            seed_syms = [dict(r) for r in srows]
            if not seed_syms:
                # File with no symbols — fall back to file_neighbors
                nb = engine.file_neighbors(repo_id, finfo["rel_path"], limit=limit)
                return {
                    "repository_id": repo_id,
                    "target": finfo["rel_path"],
                    "resolved": "file",
                    "depth": 1,
                    "impacted_count": len(nb.get("dependents", [])),
                    "impacted": nb.get("dependents", []),
                    "hotspots": [],
                    "graph": nb.get("graph", {}),
                }
        else:
            cands, _ = engine.resolve_symbols(repo_id, target, allow_semantic=True, limit=5)
            return {
                "repository_id": repo_id,
                "target": target,
                "resolved": "not_found",
                "candidates": [_symbol_brief(c) for c in cands],
                "impacted": [],
                "hotspots": [],
            }

    # Expand class seeds to include their methods so callers of members are captured
    seed_ids: set[str] = {s["id"] for s in seed_syms}
    expanded_seeds: set[str] = set(seed_ids)
    for s in seed_syms:
        if s["kind"] in ("class", "struct", "interface", "trait", "widget"):
            mrows = conn.execute(
                "SELECT id FROM symbols WHERE repo_id = ? AND parent_symbol_id = ?",
                (repo_id, s["id"]),
            ).fetchall()
            expanded_seeds.update(r["id"] for r in mrows)

    # Reverse adjacency (who depends on / calls / inherits / uses_widget X)
    conf_clause = "AND confidence IN ('lsp', 'resolved')" if strict_calls else ""
    erows = conn.execute(
        f"""
        SELECT src_symbol_id, dst_symbol_id, edge_type, confidence, call_line
        FROM edges
        WHERE repo_id = ? AND src_symbol_id IS NOT NULL AND dst_symbol_id IS NOT NULL
          AND edge_type IN ('calls', 'inherits', 'implements', 'uses_widget', 'promotes_class', 'qt_connect')
          {conf_clause}
        """,
        (repo_id,),
    ).fetchall()

    rev_adj: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for r in erows:
        rev_adj[r["dst_symbol_id"]].append((r["src_symbol_id"], r["edge_type"], r["confidence"]))

    # BFS upward through callers/dependents up to `depth`
    dist: dict[str, int] = {sid: 0 for sid in expanded_seeds}
    queue: deque[str] = deque(expanded_seeds)
    traversed_edges: list[tuple[str, str, str, str]] = []

    while queue and len(dist) < limit + len(expanded_seeds):
        cur = queue.popleft()
        cur_d = dist[cur]
        if cur_d >= depth:
            continue
        for caller_id, etype, conf in rev_adj.get(cur, []):
            traversed_edges.append((caller_id, cur, etype, conf))
            if caller_id not in dist:
                dist[caller_id] = cur_d + 1
                queue.append(caller_id)
                if len(dist) >= limit + len(expanded_seeds):
                    break

    # Hydrate all reached symbols
    all_ids = list(dist.keys())
    ph = ",".join("?" for _ in all_ids)
    srows = conn.execute(
        f"""
        SELECT s.*, f.rel_path, f.language, f.module_name
        FROM symbols s JOIN files f ON f.id = s.file_id
        WHERE s.id IN ({ph})
        """,
        all_ids,
    ).fetchall()
    sym_map = {r["id"]: dict(r) for r in srows}

    impacted_rows: list[dict[str, Any]] = []
    files_touched: dict[str, dict[str, Any]] = {}

    for sid, d in sorted(dist.items(), key=lambda kv: (kv[1], kv[0])):
        s = sym_map.get(sid)
        if not s:
            continue
        if d > 0:
            impacted_rows.append(
                {
                    **_symbol_brief(s),
                    "distance": d,
                }
            )
        rp = s["rel_path"]
        f_entry = files_touched.setdefault(
            rp,
            {
                "file": rp,
                "file_id": int(s["file_id"]),
                "module": s["module_name"],
                "language": s["language"],
                "min_distance": d,
                "affected_symbols": 0,
                "is_test": bool(s["is_test"]),
            },
        )
        f_entry["min_distance"] = min(f_entry["min_distance"], d)
        f_entry["affected_symbols"] += 1

    # Risk scoring by linked test coverage for hotspot files
    hotspots: list[dict[str, Any]] = []
    if include_risk and files_touched:
        fids = [v["file_id"] for v in files_touched.values() if not v["is_test"]]
        test_counts: dict[int, tuple[int, int]] = {}  # file_id -> (resolved_tests, inferred_tests)
        if fids:
            fph = ",".join("?" for _ in fids)
            trows = conn.execute(
                f"""
                SELECT dst_file_id, confidence, COUNT(DISTINCT src_file_id) AS cnt
                FROM edges
                WHERE repo_id = ? AND edge_type = 'tests' AND dst_file_id IN ({fph})
                GROUP BY dst_file_id, confidence
                """,
                [repo_id, *fids],
            ).fetchall()
            for tr in trows:
                fid = int(tr["dst_file_id"])
                res_c, inf_c = test_counts.get(fid, (0, 0))
                if tr["confidence"] == "resolved":
                    res_c += int(tr["cnt"])
                else:
                    inf_c += int(tr["cnt"])
                test_counts[fid] = (res_c, inf_c)

        for entry in files_touched.values():
            if entry["is_test"]:
                continue
            res_c, inf_c = test_counts.get(entry["file_id"], (0, 0))
            if res_c > 0:
                risk = "low"
            elif inf_c > 0:
                risk = "medium"
            else:
                risk = "high"
            hotspots.append(
                {
                    "file": entry["file"],
                    "module": entry["module"],
                    "min_distance": entry["min_distance"],
                    "affected_symbols": entry["affected_symbols"],
                    "linked_tests": res_c + inf_c,
                    "risk": risk,
                }
            )
        risk_order = {"high": 0, "medium": 1, "low": 2}
        hotspots.sort(key=lambda h: (risk_order[h["risk"]], h["min_distance"], -h["affected_symbols"]))

    # Build concentric impact graph for MCP App UI
    file_risk_map = {h["file"]: h["risk"] for h in hotspots}
    g_nodes: list[dict[str, Any]] = []
    for sid, d in dist.items():
        s = sym_map.get(sid)
        if not s:
            continue
        g_nodes.append(
            {
                "id": sid,
                "label": s["name"],
                "qualified_name": s["qualified_name"],
                "kind": s["kind"],
                "file": s["rel_path"],
                "language": s["language"],
                "module": s["module_name"],
                "start_line": int(s["start_line"]),
                "depth": d,
                "role": "focus" if d == 0 else f"impact_{d}",
                "risk": file_risk_map.get(s["rel_path"], "low" if s["is_test"] else "medium"),
                "is_test": bool(s["is_test"]),
            }
        )

    g_edges: list[dict[str, Any]] = []
    seen_e: set[tuple[str, str, str]] = set()
    for src_id, dst_id, etype, conf in traversed_edges:
        if src_id in sym_map and dst_id in sym_map and src_id != dst_id:
            k = (src_id, dst_id, etype)
            if k not in seen_e:
                seen_e.add(k)
                g_edges.append(
                    {
                        "id": f"imp_{len(g_edges)}",
                        "source": src_id,
                        "target": dst_id,
                        "edge_type": etype,
                        "confidence": conf,
                    }
                )

    return {
        "repository_id": repo_id,
        "target": target,
        "resolved": resolved,
        "depth": depth,
        "seeds": [_symbol_brief(s) for s in seed_syms],
        "impacted_count": len(impacted_rows),
        "impacted_files_count": len(files_touched),
        "impacted": impacted_rows[:limit],
        "hotspots": hotspots[:25],
        "graph": {
            "mode": "impact",
            "layout": "concentric",
            "focus_id": seed_syms[0]["id"],
            "nodes": g_nodes,
            "edges": g_edges,
        },
    }
