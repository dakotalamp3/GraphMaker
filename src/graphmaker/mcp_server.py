"""GraphMaker MCP Server (stdio) with Antigravity MCP App UI support."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

import mcp.types as mcp_types
from mcp.server.mcpserver import MCPServer

from graphmaker.config import GraphMakerConfig
from graphmaker.graph import (
    GraphEngine,
    analyze_impact as run_analyze_impact,
    check_freshness,
    explore_code as run_explore_code,
    query_graph as run_query_graph,
    rank_files as run_rank_files,
    read_file_lines,
    search_code as run_search_code,
)
from graphmaker.indexer import IndexerPipeline
from graphmaker.lsp import LspManager, generate_compile_commands as run_generate_compdb
from graphmaker.memory import MemoryStore
from graphmaker.repos.manager import RepoManager
from graphmaker.storage.db import Database
from graphmaker.storage.queries import StorageQueries

APP_URI = "ui://graphmaker/app.html"

INLINE_UI_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
}

EXPLORER_UI_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "GraphMaker", "hideFloatingComposer": True},
            {"type": "global", "title": "GraphMaker"},
        ]
    },
}

APP_ONLY_META: dict[str, Any] = {
    "ui": {"visibility": ["app"]},
}

_FALLBACK_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>GraphMaker</title></head>
<body style="font-family:system-ui,sans-serif;padding:24px;">
  <h2>GraphMaker UI bundle not built yet</h2>
  <p>Run <code>cd ui &amp;&amp; npm install &amp;&amp; npm run build</code> to generate the self-contained UI.</p>
</body>
</html>
"""


def _load_app_html() -> str:
    """Resolve UI bundle path (supports GRAPHMAKER_APP_HTML env var for hot iteration)."""
    candidates: list[Path] = []
    env_html = os.environ.get("GRAPHMAKER_APP_HTML")
    if env_html:
        candidates.append(Path(env_html).expanduser())
    pkg_dir = Path(__file__).resolve().parent
    candidates.append(pkg_dir / "ui_assets" / "index.html")
    # Dev layout: <repo>/src/graphmaker -> <repo>/ui/dist/index.html
    candidates.append(pkg_dir.parent.parent / "ui" / "dist" / "index.html")
    for cand in candidates:
        if cand.is_file():
            return cand.read_text(encoding="utf-8")
    return _FALLBACK_HTML


def _make_result(text_summary: str, payload: dict[str, Any], *, is_error: bool = False) -> mcp_types.CallToolResult:
    """Create a CallToolResult with concise model text and bounded structuredContent (< 900 KiB)."""
    encoded = json.dumps(payload, ensure_ascii=False)
    safe_payload = payload
    if len(encoded.encode("utf-8")) > 900_000:
        # Trim large graph arrays if needed so trajectory stays well below the 1 MiB cap
        safe_payload = dict(payload)
        if "graph" in safe_payload and isinstance(safe_payload["graph"], dict):
            g = dict(safe_payload["graph"])
            g["nodes"] = g.get("nodes", [])[:120]
            g["edges"] = g.get("edges", [])[:300]
            g["truncated"] = True
            safe_payload["graph"] = g
    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=text_summary)],
        structuredContent=safe_payload,
        isError=is_error,
    )


def _format_json_text(payload: dict[str, Any], *, max_chars: int = 12000) -> str:
    """Compact text view for the LLM without duplicating heavy UI graph arrays."""
    slim = {k: v for k, v in payload.items() if k != "graph"}
    if "graph" in payload and isinstance(payload["graph"], dict):
        g = payload["graph"]
        slim["graph_summary"] = {
            "mode": g.get("mode"),
            "nodes": len(g.get("nodes", [])),
            "edges": len(g.get("edges", [])),
        }
    txt = json.dumps(slim, indent=2, ensure_ascii=False)
    if len(txt) > max_chars:
        return txt[:max_chars] + "\n... [truncated]"
    return txt


def create_server(config: GraphMakerConfig | None = None) -> tuple[MCPServer, Database, LspManager]:
    """Construct and wire the GraphMaker MCPServer with all tools and ui:// resource."""
    cfg = config or GraphMakerConfig()
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    queries = StorageQueries(db)
    repo_mgr = RepoManager(cfg, queries)
    pipeline = IndexerPipeline(cfg, db)
    engine = GraphEngine(db)
    memory = MemoryStore(db)
    lsp_mgr = LspManager(cfg)

    mcp = MCPServer(
        "graphmaker",
        instructions=(
            "GraphMaker is a 100% local multi-language code graph MCP server (C/C++/Qt .ui/.qrc, "
            "Visual Studio .sln/.vcxproj/.csproj, Python, JS/TS, C#, Go, Rust, Java) supporting both "
            "local folders and Git URLs. Use list_repositories/index_repository first, then query symbols, "
            "callers, traces, file neighbors, impact, tests, and durable repository memory."
        ),
    )

    # --- UI Resource ---

    @mcp.resource(
        APP_URI,
        name="GraphMaker Explorer UI",
        description="Interactive offline code graph explorer, impact map, repo manager, and memory panel",
        mime_type="text/html;profile=mcp-app",
        meta={"ui": {"prefersBorder": False}},
    )
    def graphmaker_ui_html() -> str:
        return _load_app_html()

    # --- Repository Management Tools ---

    @mcp.tool(title="List indexed repositories")
    def list_repositories(query: str | None = None) -> mcp_types.CallToolResult:
        """List all indexed local folders and cached Git repositories."""
        repos = queries.list_repositories(query=query)
        payload = {"count": len(repos), "repositories": repos}
        return _make_result(_format_json_text(payload), payload)

    @mcp.tool(title="Index local folder or Git repository")
    def index_repository(
        source: str,
        name: str | None = None,
        branch: str | None = None,
        force: bool = False,
    ) -> mcp_types.CallToolResult:
        """Register and incrementally index a local directory (SVN/Git/folder) or remote Git URL."""
        try:
            res = pipeline.index_repository(source, name=name, branch=branch, force=force)
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error indexing repository: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Remove repository from index")
    def remove_repository(repository_id: str, delete_cache: bool = True) -> mcp_types.CallToolResult:
        """Remove a repository from GraphMaker's SQLite index (never deletes user's local folders)."""
        try:
            res = repo_mgr.remove_repository(repository_id, delete_cache=delete_cache)
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error removing repository: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Repository graph statistics and freshness")
    def graph_stats(repository_id: str | None = None) -> mcp_types.CallToolResult:
        """Return language breakdown, symbol/edge counts, modules, index freshness, and LSP status."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            fresh = check_freshness(db, repo)
            stats = engine.graph_stats(repo, freshness=fresh)
            stats["lsp"] = lsp_mgr.status(repo)
            return _make_result(_format_json_text(stats), stats)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Generate compile_commands.json from Visual Studio")
    def generate_compile_commands(
        repository_id: str | None = None,
        sln_path: str | None = None,
        configuration: str = "Debug",
        platform: str = "x64",
        qt_dir: str | None = None,
    ) -> mcp_types.CallToolResult:
        """Parse Visual Studio .sln/.vcxproj/.props into compile_commands.json for clangd LSP precision."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            out_path = cfg.compdb_dir / repo.id / "compile_commands.json"
            res = run_generate_compdb(
                repo.root_path,
                out_path,
                sln_path=sln_path,
                configuration=configuration,
                platform=platform,
                qt_dir=qt_dir,
            )
            lsp_cfg = dict(repo.lsp_config)
            lsp_cfg["compile_commands_dir"] = str(out_path.parent)
            queries.update_repository_lsp_config(repo.id, lsp_cfg)
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error generating compile_commands.json: {exc}", {"error": str(exc)}, is_error=True)

    # --- Navigation & Search Tools ---

    @mcp.tool(title="Find symbols by name")
    def find_symbol(
        query: str,
        repository_id: str | None = None,
        kind: str | None = None,
        limit: int = 25,
    ) -> mcp_types.CallToolResult:
        """Find classes, structs, functions, methods, Qt forms, or signals/slots matching a query."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = engine.find_symbol(repo.id, query, kind=kind, limit=max(1, min(100, limit)))
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Inspect symbol source and neighbors", meta=INLINE_UI_META)
    def get_node(
        symbol: str,
        repository_id: str | None = None,
        strict_calls: bool = False,
        limit: int = 12,
    ) -> mcp_types.CallToolResult:
        """Return a symbol's source body, callers, callees, implementers, and interactive ego-graph."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = engine.get_node(repo, symbol, strict_calls=strict_calls, limit=max(1, min(100, limit)))
            res["view"] = "graph"
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Read source file lines")
    def read_code(
        file: str,
        start_line: int = 1,
        end_line: int = 120,
        repository_id: str | None = None,
    ) -> mcp_types.CallToolResult:
        """Read a line range from an indexed repository file."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = read_file_lines(repo.root_path, file, start_line=start_line, end_line=end_line)
            return _make_result(res.get("code") or _format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Full-text code search (FTS5)")
    def search_code(
        query: str,
        repository_id: str | None = None,
        language: str | None = None,
        path_prefix: str | None = None,
        limit: int = 25,
    ) -> mcp_types.CallToolResult:
        """Full-text BM25 search across indexed source files."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = run_search_code(
                engine, repo.id, query, language=language, path_prefix=path_prefix, limit=max(1, min(100, limit))
            )
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    # --- Graph & Analysis Tools ---

    @mcp.tool(title="List callers of a symbol")
    async def get_callers(
        symbol: str,
        repository_id: str | None = None,
        strict_calls: bool = True,
        use_lsp: bool = True,
        limit: int = 25,
    ) -> mcp_types.CallToolResult:
        """Find callers of a symbol (or class members & Qt .ui usages), optionally enriched by LSP (clangd/etc.)."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = engine.get_callers(repo.id, symbol, strict_calls=strict_calls, limit=max(1, min(200, limit)))
            if use_lsp and res.get("resolved") != "not_found" and "symbol" in res:
                res = await lsp_mgr.enrich_callers(engine, repo, res["symbol"], res)
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="List callees of a symbol")
    def get_callees(
        symbol: str,
        repository_id: str | None = None,
        strict_calls: bool = True,
        limit: int = 25,
    ) -> mcp_types.CallToolResult:
        """Find symbols called or referenced by the given symbol."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = engine.get_callees(repo.id, symbol, strict_calls=strict_calls, limit=max(1, min(200, limit)))
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Trace directed call paths", meta=INLINE_UI_META)
    def trace_calls(
        src: str,
        tgt: str,
        repository_id: str | None = None,
        k_paths: int = 3,
        max_depth: int = 8,
        strict_calls: bool = True,
    ) -> mcp_types.CallToolResult:
        """Find up to k directed call paths from src symbol to tgt symbol and render them visually."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = engine.trace_calls(
                repo.id,
                src,
                tgt,
                k_paths=max(1, min(10, k_paths)),
                max_depth=max(1, min(12, max_depth)),
                strict_calls=strict_calls,
            )
            res["view"] = "graph"
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="File dependencies and dependents", meta=INLINE_UI_META)
    def file_neighbors(
        file: str,
        repository_id: str | None = None,
        symbols_only: bool = False,
        limit: int = 50,
    ) -> mcp_types.CallToolResult:
        """List what a file includes/imports and what depends on it (including Qt .ui/.vcxproj), or its symbols."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = engine.file_neighbors(repo.id, file, symbols_only=symbols_only, limit=max(1, min(200, limit)))
            res["view"] = "graph"
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="File imports and exports")
    def imports_exports(file: str, repository_id: str | None = None) -> mcp_types.CallToolResult:
        """List incoming dependents and outgoing imports/#includes for a file."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            nb = engine.file_neighbors(repo.id, file, symbols_only=False, limit=100)
            res = {
                "repository_id": repo.id,
                "file": nb.get("file", file),
                "imports_and_includes": nb.get("dependencies", []),
                "imported_by": nb.get("dependents", []),
                "defined_symbols": [s["qualified_name"] for s in nb.get("symbols", [])],
            }
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Analyze change impact and test risk", meta=INLINE_UI_META)
    def analyze_impact(
        target: str,
        repository_id: str | None = None,
        depth: int = 2,
        include_risk: bool = True,
        limit: int = 60,
        strict_calls: bool = False,
    ) -> mcp_types.CallToolResult:
        """Compute 1..3-hop change impact fanout with hotspot test-coverage risk and visual impact rings."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = run_analyze_impact(
                engine,
                repo.id,
                target,
                depth=depth,
                include_risk=include_risk,
                limit=max(1, min(200, limit)),
                strict_calls=strict_calls,
            )
            res["view"] = "graph"
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Find linked tests")
    def tests_for(
        target: str,
        repository_id: str | None = None,
        limit: int = 30,
    ) -> mcp_types.CallToolResult:
        """Locate test files and test functions linked to a symbol or file."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = engine.tests_for(repo.id, target, limit=max(1, min(100, limit)))
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Explore code area or planned change")
    def explore_code(
        symbols: list[str] | None = None,
        files: list[str] | None = None,
        question: str | None = None,
        intent: str = "explore",
        repository_id: str | None = None,
        limit: int = 20,
    ) -> mcp_types.CallToolResult:
        """Inspect definitions, sources, and callers; intent='change' adds external callers, siblings, and tests."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = run_explore_code(
                engine,
                repo,
                symbols=symbols,
                files=files,
                question=question,
                intent="change" if intent == "change" else "explore",
                limit=max(1, min(100, limit)),
            )
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Query code graph with natural language")
    def query_graph(
        question: str,
        repository_id: str | None = None,
        budget: int = 5000,
        k: int = 8,
        skeleton: bool = False,
        paths: list[str] | None = None,
    ) -> mcp_types.CallToolResult:
        """Answer a codebase question using FTS5 BM25 + graph neighbors within a token budget."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = run_query_graph(
                engine,
                repo,
                question,
                budget=budget,
                k=max(1, min(30, k)),
                skeleton=skeleton,
                paths=paths,
            )
            return _make_result(_format_json_text(res, max_chars=24000), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Rank most relevant files for a question")
    def rank_files(
        question: str,
        repository_id: str | None = None,
        paths: list[str] | None = None,
        limit: int = 15,
    ) -> mcp_types.CallToolResult:
        """Return files ranked by FTS5 BM25 relevance and dependency centrality."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = run_rank_files(engine, repo.id, question, paths=paths, limit=max(1, min(50, limit)))
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error: {exc}", {"error": str(exc)}, is_error=True)

    # --- Repository Memory Tools ---

    @mcp.tool(title="Remember repository decision or gotcha")
    def remember(
        text: str,
        repository_id: str | None = None,
        tags: list[str] | None = None,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
        occurred_at: str | None = None,
    ) -> mcp_types.CallToolResult:
        """Save a durable architectural decision, constraint, or gotcha locally for this repository."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = memory.remember(
                repo.id, text, tags=tags, paths=paths, symbols=symbols, occurred_at=occurred_at
            )
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error saving memory: {exc}", {"error": str(exc)}, is_error=True)

    @mcp.tool(title="Recall saved repository memory")
    def recall(
        query: str,
        repository_id: str | None = None,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
        k: int = 10,
        latest_only: bool = True,
    ) -> mcp_types.CallToolResult:
        """Retrieve saved repository decisions and gotchas boosted by current file paths and symbols."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            res = memory.recall(
                repo.id, query, paths=paths, symbols=symbols, k=max(1, min(50, k)), latest_only=latest_only
            )
            return _make_result(_format_json_text(res), res)
        except Exception as exc:
            return _make_result(f"Error recalling memory: {exc}", {"error": str(exc)}, is_error=True)

    # --- Interactive Explorer Entrypoint Tool ---

    @mcp.tool(name="open_graph_explorer", title="GraphMaker", meta=EXPLORER_UI_META)
    def open_graph_explorer(
        repository_id: str | None = None,
        view: str = "graph",
        target: str | None = None,
    ) -> mcp_types.CallToolResult:
        """Open the interactive GraphMaker Code Graph Explorer (side pane / full-page sidebar / inline)."""
        repos = queries.list_repositories()
        active_repo = None
        if repository_id:
            active_repo = queries.find_repository(repository_id)
        elif repos:
            active_repo = queries.get_repository(repos[0]["id"])

        payload: dict[str, Any] = {
            "view": view,
            "repositories": repos,
            "active_repository_id": active_repo.id if active_repo else None,
            "lsp": lsp_mgr.status(active_repo),
        }
        if active_repo is not None:
            fresh = check_freshness(db, active_repo)
            payload["stats"] = engine.graph_stats(active_repo, freshness=fresh)
            if target:
                imp = run_analyze_impact(engine, active_repo.id, target, depth=2, include_risk=True)
                payload["graph"] = imp.get("graph") or engine.get_graph_slice(active_repo.id, mode="files")
                payload["impact"] = {k: v for k, v in imp.items() if k != "graph"}
            else:
                payload["graph"] = engine.get_graph_slice(active_repo.id, mode="files", max_nodes=140)
            payload["memories"] = memory.list_memories(active_repo.id, limit=50)
            summary = f"Opened GraphMaker Explorer for '{active_repo.name}' ({payload['stats']['totals']['files']} files, {payload['stats']['totals']['symbols']} symbols)."
        else:
            payload["graph"] = {"mode": "files", "layout": "cose", "nodes": [], "edges": []}
            payload["memories"] = []
            summary = "Opened GraphMaker Explorer. No repositories indexed yet — add a local folder or Git URL."
        return _make_result(summary, payload)

    # --- App-Only Tools (hidden from model, callable by MCP App UI) ---

    @mcp.tool(meta=APP_ONLY_META)
    def app_get_bootstrap(repository_id: str | None = None) -> mcp_types.CallToolResult:
        """Load initial Explorer state: repositories, active stats, graph slice, LSP status, and memories."""
        return open_graph_explorer(repository_id=repository_id, view="graph")

    @mcp.tool(meta=APP_ONLY_META)
    def app_get_graph_slice(
        repository_id: str,
        mode: str = "files",
        module: str | None = None,
        language: str | None = None,
        edge_types: list[str] | None = None,
        max_nodes: int = 180,
    ) -> mcp_types.CallToolResult:
        """Fetch a filtered file-level or symbol-level graph slice for Cytoscape rendering."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            sl = engine.get_graph_slice(
                repo.id,
                mode=mode,
                module=module or None,
                language=language or None,
                edge_types=edge_types or None,
                max_nodes=max(20, min(400, max_nodes)),
            )
            return _make_result("ok", {"repository_id": repo.id, "graph": sl})
        except Exception as exc:
            return _make_result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(meta=APP_ONLY_META)
    def app_get_node_detail(repository_id: str, node_id: str) -> mcp_types.CallToolResult:
        """Fetch source snippet, callers, callees, and absolute file path for a clicked graph node."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            if node_id.startswith("file::"):
                rel_path = node_id[len("file::") :]
                nb = engine.file_neighbors(repo.id, rel_path, symbols_only=False, limit=40)
                src = read_file_lines(repo.root_path, rel_path, start_line=1, end_line=160)
                payload = {
                    "kind": "file",
                    "repository_id": repo.id,
                    "file": rel_path,
                    "abs_path": src.get("abs_path", str((Path(repo.root_path) / rel_path).resolve())),
                    "source": src.get("code", ""),
                    "dependencies": nb.get("dependencies", []),
                    "dependents": nb.get("dependents", []),
                    "symbols": nb.get("symbols", []),
                }
                return _make_result("ok", payload)
            detail = engine.get_node(repo, node_id, strict_calls=False, limit=25)
            detail["kind"] = "symbol"
            return _make_result("ok", detail)
        except Exception as exc:
            return _make_result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(meta=APP_ONLY_META)
    def app_run_impact(repository_id: str, target: str, depth: int = 2) -> mcp_types.CallToolResult:
        """Run impact analysis from the Explorer UI."""
        return analyze_impact(target=target, repository_id=repository_id, depth=depth, include_risk=True)

    @mcp.tool(meta=APP_ONLY_META)
    def app_run_trace(repository_id: str, src: str, tgt: str) -> mcp_types.CallToolResult:
        """Run directed call trace from the Explorer UI."""
        return trace_calls(src=src, tgt=tgt, repository_id=repository_id, strict_calls=False)

    @mcp.tool(meta=APP_ONLY_META)
    def app_index_repo(
        source: str, name: str | None = None, branch: str | None = None, force: bool = False
    ) -> mcp_types.CallToolResult:
        """Register or re-index a repository from the UI Repos tab."""
        return index_repository(source=source, name=name, branch=branch, force=force)

    @mcp.tool(meta=APP_ONLY_META)
    def app_remove_repo(repository_id: str) -> mcp_types.CallToolResult:
        """Remove a repository from the UI Repos tab."""
        return remove_repository(repository_id=repository_id, delete_cache=True)

    @mcp.tool(meta=APP_ONLY_META)
    def app_generate_compdb(
        repository_id: str, configuration: str = "Debug", platform: str = "x64", qt_dir: str | None = None
    ) -> mcp_types.CallToolResult:
        """Generate compile_commands.json from the UI Repos tab."""
        return generate_compile_commands(
            repository_id=repository_id, configuration=configuration, platform=platform, qt_dir=qt_dir
        )

    @mcp.tool(meta=APP_ONLY_META)
    def app_list_memories(repository_id: str, query: str | None = None) -> mcp_types.CallToolResult:
        """List or search memories from the UI Memory tab."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            if query and query.strip():
                res = memory.recall(repo.id, query.strip(), k=50)
                return _make_result("ok", {"repository_id": repo.id, "memories": res["facts"]})
            items = memory.list_memories(repo.id, limit=100)
            return _make_result("ok", {"repository_id": repo.id, "memories": items})
        except Exception as exc:
            return _make_result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(meta=APP_ONLY_META)
    def app_save_memory(
        repository_id: str,
        text: str,
        memory_id: str | None = None,
        tags: list[str] | None = None,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
    ) -> mcp_types.CallToolResult:
        """Create or update a memory note from the UI Memory tab."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            if memory_id:
                rec = memory.update_memory(memory_id, text=text, tags=tags, paths=paths, symbols=symbols)
            else:
                rec = memory.remember(repo.id, text, tags=tags, paths=paths, symbols=symbols)
            return _make_result("ok", {"memory": rec})
        except Exception as exc:
            return _make_result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(meta=APP_ONLY_META)
    def app_delete_memory(memory_id: str) -> mcp_types.CallToolResult:
        """Delete a memory note from the UI Memory tab."""
        try:
            ok = memory.delete_memory(memory_id)
            return _make_result("ok", {"deleted": ok, "memory_id": memory_id})
        except Exception as exc:
            return _make_result(str(exc), {"error": str(exc)}, is_error=True)

    @mcp.tool(meta=APP_ONLY_META)
    def app_export_memories(repository_id: str) -> mcp_types.CallToolResult:
        """Export active repository memories as Markdown."""
        try:
            repo = repo_mgr.resolve_repository(repository_id)
            md = memory.export_markdown(repo.id)
            return _make_result(md, {"repository_id": repo.id, "markdown": md})
        except Exception as exc:
            return _make_result(str(exc), {"error": str(exc)}, is_error=True)

    return mcp, db, lsp_mgr


def run_server(config: GraphMakerConfig | None = None) -> None:
    mcp, db, _lsp = create_server(config)
    try:
        mcp.run(transport="stdio")
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="graphmaker-mcp")
    parser.add_argument("--data-dir", type=str, default=None, help="Persistent GraphMaker data directory")
    args = parser.parse_args()
    cfg = GraphMakerConfig(data_dir=Path(args.data_dir)) if args.data_dir else GraphMakerConfig()
    run_server(cfg)


if __name__ == "__main__":
    main()
