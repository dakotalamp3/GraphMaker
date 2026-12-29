"""Cross-file edge resolution (imports, #includes, calls, inheritance, Qt links)."""

from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
from typing import Any

from graphmaker.storage.db import Database

_FILE_EDGE_TYPES = frozenset({"includes", "imports", "project_ref"})
_SYMBOL_EDGE_TYPES = frozenset(
    {"calls", "inherits", "implements", "uses_widget", "promotes_class", "qt_connect"}
)
_JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs", "/index.ts", "/index.tsx", "/index.js")


def _normalize_rel_path(base_rel: str, raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    base_dir = PurePosixPath(base_rel).parent
    joined = base_dir / cleaned
    parts: list[str] = []
    for p in joined.parts:
        if p == ".":
            continue
        if p == ".." and parts and parts[-1] != "..":
            parts.pop()
        else:
            parts.append(p)
    return "/".join(parts)


def _match_file_target(
    src_rel: str,
    src_lang: str,
    raw: str,
    path_to_id: dict[str, int],
    path_low_to_id: dict[str, int],
    suffix_to_ids: dict[str, list[int]],
) -> int | None:
    cleaned = raw.strip().replace("\\", "/").strip('"<>')
    if not cleaned:
        return None

    # 1. Direct exact path (case-sensitive, then case-insensitive for Windows/MSVC)
    if cleaned in path_to_id:
        return path_to_id[cleaned]
    low = cleaned.lower()
    if low in path_low_to_id:
        return path_low_to_id[low]

    # 2. Relative path from source directory
    rel_joined = _normalize_rel_path(src_rel, cleaned)
    if rel_joined in path_to_id:
        return path_to_id[rel_joined]
    if rel_joined.lower() in path_low_to_id:
        return path_low_to_id[rel_joined.lower()]

    # 3. Language-specific module paths
    if src_lang in ("javascript", "typescript", "tsx") and cleaned.startswith("."):
        for ext in _JS_EXTS:
            cand = rel_joined + ext
            if cand in path_to_id:
                return path_to_id[cand]

    if src_lang == "python":
        mod_path = cleaned.lstrip(".").replace(".", "/")
        for cand in (f"{mod_path}.py", f"{mod_path}/__init__.py", f"src/{mod_path}.py", f"src/{mod_path}/__init__.py"):
            if cand in path_to_id:
                return path_to_id[cand]
            # Suffix match for nested packages
            hits = suffix_to_ids.get(cand.lower())
            if hits and len(hits) == 1:
                return hits[0]

    # 4. Suffix match (great for C++ `#include "ui_core/RatioPanelManager.h"` or `"Foo.h"`)
    hits = suffix_to_ids.get(low)
    if hits:
        if len(hits) == 1:
            return hits[0]
        # Prefer file in same top-level module
        src_top = src_rel.split("/", 1)[0]
        for fid in hits:
            # Caller passes small number of hits; exact check done outside if needed
            return fid
    return None


def _extract_method_name(raw_call: str) -> tuple[str | None, str]:
    """Split a call expression like 'obj.method' / 'ptr->method' / 'Ns::fn' into (qualifier, leaf)."""
    cleaned = raw_call.strip()
    if "->" in cleaned:
        left, right = cleaned.rsplit("->", 1)
        return left.strip(), right.strip()
    if "::" in cleaned:
        left, right = cleaned.rsplit("::", 1)
        return left.strip(), right.strip()
    if "." in cleaned:
        left, right = cleaned.rsplit(".", 1)
        return left.strip(), right.strip()
    return None, cleaned


def resolve_repo_edges(db: Database, repo_id: str) -> dict[str, int]:
    """Resolve file-level and symbol-level edges for a repository in SQLite."""
    conn = db.conn

    # Build file lookup tables
    file_rows = conn.execute(
        "SELECT id, rel_path, language, module_name FROM files WHERE repo_id = ?",
        (repo_id,),
    ).fetchall()
    file_by_id: dict[int, dict[str, Any]] = {int(r["id"]): dict(r) for r in file_rows}
    path_to_id: dict[str, int] = {}
    path_low_to_id: dict[str, int] = {}
    suffix_to_ids: dict[str, list[int]] = defaultdict(list)

    for fid, info in file_by_id.items():
        rp: str = info["rel_path"]
        path_to_id[rp] = fid
        path_low_to_id[rp.lower()] = fid
        parts = rp.lower().split("/")
        # Index trailing 1, 2, 3 path segments for #include / import suffix matching
        for k in range(1, min(4, len(parts)) + 1):
            suffix = "/".join(parts[-k:])
            suffix_to_ids[suffix].append(fid)

    # Pass 1: Resolve file-level edges
    file_edges = conn.execute(
        """
        SELECT id, src_file_id, dst_raw_name
        FROM edges
        WHERE repo_id = ? AND edge_type IN ('includes', 'imports', 'project_ref')
        """,
        (repo_id,),
    ).fetchall()

    file_updates: list[tuple[int | None, str, int]] = []
    file_deps: dict[int, set[int]] = defaultdict(set)
    resolved_files = 0
    for row in file_edges:
        eid = int(row["id"])
        src_fid = int(row["src_file_id"])
        src_info = file_by_id.get(src_fid)
        if not src_info:
            continue
        dst_fid = _match_file_target(
            src_info["rel_path"],
            src_info["language"],
            row["dst_raw_name"],
            path_to_id,
            path_low_to_id,
            suffix_to_ids,
        )
        if dst_fid is not None and dst_fid != src_fid:
            file_deps[src_fid].add(dst_fid)
            file_updates.append((dst_fid, "resolved", eid))
            resolved_files += 1
        else:
            file_updates.append((None, "inferred", eid))

    # Build symbol lookup tables
    sym_rows = conn.execute(
        """
        SELECT id, file_id, name, qualified_name, kind, parent_symbol_id, extra_json
        FROM symbols
        WHERE repo_id = ?
        """,
        (repo_id,),
    ).fetchall()

    syms_by_qname: dict[str, list[dict[str, Any]]] = defaultdict(list)
    syms_by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
    syms_by_file_name: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    syms_by_parent_name: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    sym_by_id: dict[str, dict[str, Any]] = {}

    for r in sym_rows:
        d = dict(r)
        d["_is_decl_only"] = '"declaration_only": true' in (d.get("extra_json") or "")
        sid = d["id"]
        sym_by_id[sid] = d
        syms_by_qname[d["qualified_name"]].append(d)
        syms_by_name[d["name"]].append(d)
        syms_by_file_name[(int(d["file_id"]), d["name"])].append(d)
        if d["parent_symbol_id"]:
            syms_by_parent_name[(d["parent_symbol_id"], d["name"])].append(d)

    # Link cross-file out-of-line methods (e.g. C++ `Foo::bar` in .cpp -> `class Foo` in .h)
    parent_updates: list[tuple[str, str]] = []
    for d in sym_by_id.values():
        if d["parent_symbol_id"] is None and d["kind"] in ("method", "constructor", "slot", "signal"):
            qn = d["qualified_name"]
            owner_q = qn.rsplit("::", 1)[0] if "::" in qn else (qn.rsplit(".", 1)[0] if "." in qn else "")
            if owner_q:
                owner_cands = [
                    c for c in syms_by_qname.get(owner_q, [])
                    if c["kind"] in ("class", "struct", "interface", "trait", "widget")
                ]
                if not owner_cands and "::" not in owner_q:
                    owner_cands = [
                        c for c in syms_by_name.get(owner_q, [])
                        if c["kind"] in ("class", "struct", "interface", "trait", "widget")
                    ]
                if owner_cands:
                    owner_id = owner_cands[0]["id"]
                    d["parent_symbol_id"] = owner_id
                    syms_by_parent_name[(owner_id, d["name"])].append(d)
                    parent_updates.append((owner_id, d["id"]))

    def _upgrade_to_definition(sym: dict[str, Any]) -> dict[str, Any]:
        """In C/C++, redirect a header declaration stub to its .cpp definition when available."""
        if not sym["_is_decl_only"]:
            return sym
        defs = [s for s in syms_by_qname.get(sym["qualified_name"], []) if not s["_is_decl_only"]]
        return defs[0] if defs else sym

    # Prefer definitions over declaration-only stubs when multiple match
    def _pick_best(cands: list[dict[str, Any]], src_fid: int, src_mod: str) -> dict[str, Any]:
        if len(cands) == 1:
            return _upgrade_to_definition(cands[0])
        defs = [c for c in cands if not c["_is_decl_only"]]
        pool = defs if defs else cands
        deps = file_deps.get(src_fid, set())
        for c in pool:
            if int(c["file_id"]) == src_fid:
                return c
        for c in pool:
            if int(c["file_id"]) in deps:
                return c
        for c in pool:
            finfo = file_by_id.get(int(c["file_id"]))
            if finfo and finfo["module_name"] == src_mod:
                return c
        return _upgrade_to_definition(pool[0])

    # Pass 2: Resolve symbol-level edges
    sym_edges = conn.execute(
        """
        SELECT id, src_file_id, src_symbol_id, dst_raw_name, edge_type, confidence
        FROM edges
        WHERE repo_id = ? AND edge_type IN ('calls', 'inherits', 'implements', 'uses_widget', 'promotes_class', 'qt_connect')
        """,
        (repo_id,),
    ).fetchall()

    sym_updates: list[tuple[str | None, int | None, str, int]] = []
    resolved_syms = 0
    inferred_syms = 0

    for row in sym_edges:
        eid = int(row["id"])
        src_fid = int(row["src_file_id"])
        src_sid = row["src_symbol_id"]
        raw = row["dst_raw_name"].strip()
        etype = row["edge_type"]
        if row["confidence"] == "lsp":
            continue  # preserve LSP-verified edges

        src_info = file_by_id.get(src_fid, {})
        src_mod = src_info.get("module_name", "")
        deps = file_deps.get(src_fid, set())
        src_sym = sym_by_id.get(src_sid) if src_sid else None
        src_parent = src_sym["parent_symbol_id"] if src_sym else None

        dst_sym: dict[str, Any] | None = None
        conf = "inferred"

        # 1. Exact qualified name match (e.g., `MainPanel::onApplyClicked`, `ns::Foo`)
        q_cands = syms_by_qname.get(raw)
        if not q_cands and "::" in raw:
            # Also match suffix of qualified name (e.g., `MainPanel::sig` matching `app::MainPanel::sig`)
            suffix = "::" + raw
            q_cands = [s for qn, slist in syms_by_qname.items() if qn.endswith(suffix) for s in slist]
        if q_cands:
            dst_sym = _pick_best(q_cands, src_fid, src_mod)
            conf = "resolved"

        # 2. Qualifier + leaf resolution (`self.foo`, `this->foo`, `Type.foo`, `obj.foo`)
        if dst_sym is None:
            qual, leaf = _extract_method_name(raw)
            if qual in ("self", "this", "super", "cls") and src_parent:
                parent_hits = syms_by_parent_name.get((src_parent, leaf))
                if parent_hits:
                    dst_sym = parent_hits[0]
                    conf = "resolved"
            elif qual:
                # Try `Qual.leaf` or `Qual::leaf`
                for sep in ("::", "."):
                    cand_q = f"{qual}{sep}{leaf}"
                    if cand_q in syms_by_qname:
                        dst_sym = _pick_best(syms_by_qname[cand_q], src_fid, src_mod)
                        conf = "resolved"
                        break
            if dst_sym is None and leaf:
                # Same file match
                same_file_hits = syms_by_file_name.get((src_fid, leaf))
                if same_file_hits:
                    dst_sym = _pick_best(same_file_hits, src_fid, src_mod)
                    conf = "resolved"
                else:
                    # Directly imported / included file match
                    dep_hits = [
                        s
                        for s in syms_by_name.get(leaf, [])
                        if int(s["file_id"]) in deps
                    ]
                    if dep_hits:
                        dst_sym = _upgrade_to_definition(_pick_best(dep_hits, src_fid, src_mod))
                        conf = "resolved"
                    else:
                        # Global name match
                        all_hits = syms_by_name.get(leaf, [])
                        if etype in ("inherits", "implements", "promotes_class", "uses_widget"):
                            type_hits = [
                                s
                                for s in all_hits
                                if s["kind"] in ("class", "struct", "interface", "trait", "widget", "type")
                            ]
                            if type_hits:
                                dst_sym = _pick_best(type_hits, src_fid, src_mod)
                                conf = "resolved" if len(type_hits) == 1 else "inferred"
                        elif len(all_hits) == 1:
                            dst_sym = all_hits[0]
                            conf = "resolved" if not qual else "inferred"
                        elif 1 < len(all_hits) <= 5:
                            # Same-module preference as inferred edge
                            mod_hits = [
                                s
                                for s in all_hits
                                if file_by_id.get(int(s["file_id"]), {}).get("module_name") == src_mod
                            ]
                            if len(mod_hits) == 1:
                                dst_sym = mod_hits[0]
                                conf = "inferred"

        if dst_sym is not None:
            sym_updates.append((dst_sym["id"], int(dst_sym["file_id"]), conf, eid))
            if conf == "resolved":
                resolved_syms += 1
            else:
                inferred_syms += 1
        else:
            sym_updates.append((None, None, "inferred", eid))

    with db.transaction() as tx:
        if parent_updates:
            tx.executemany(
                "UPDATE symbols SET parent_symbol_id = ? WHERE id = ?",
                parent_updates,
            )
        if file_updates:
            tx.executemany(
                "UPDATE edges SET dst_file_id = ?, confidence = ? WHERE id = ?",
                file_updates,
            )
        if sym_updates:
            tx.executemany(
                "UPDATE edges SET dst_symbol_id = ?, dst_file_id = ?, confidence = ? WHERE id = ?",
                sym_updates,
            )

    return {
        "resolved_file_edges": resolved_files,
        "resolved_symbol_edges": resolved_syms,
        "inferred_symbol_edges": inferred_syms,
    }
