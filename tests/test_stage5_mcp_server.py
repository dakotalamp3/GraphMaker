"""Stage 5 tests: MCP server protocol metadata, UI resource, model tools, and app-only tools."""

from __future__ import annotations

from pathlib import Path

import pytest

from graphmaker.config import GraphMakerConfig
from graphmaker.mcp_server import APP_URI, create_server


@pytest.mark.asyncio
async def test_mcp_server_tools_resources_and_workflow(tmp_path: Path) -> None:
    proj = tmp_path / "mini_repo"
    proj.mkdir()
    (proj / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\ndef compute(x):\n    return add(x, 1)\n",
        encoding="utf-8",
    )
    (proj / "test_calc.py").write_text(
        "from calc import compute\ndef test_compute():\n    assert compute(2) == 3\n",
        encoding="utf-8",
    )

    cfg = GraphMakerConfig(data_dir=tmp_path / "gm_data")
    mcp, db, lsp = create_server(cfg)
    try:
        # 1. Verify tools list and MCP App UI metadata
        tools = await mcp.list_tools()
        by_name = {t.name: t for t in tools}

        assert "open_graph_explorer" in by_name
        exp_meta = by_name["open_graph_explorer"].meta or {}
        assert exp_meta["ui"]["resourceUri"] == APP_URI
        eps = exp_meta["com.google.antigravity/ui"]["entrypoints"]
        assert {e["type"] for e in eps} == {"aux_pane", "global"}

        assert by_name["analyze_impact"].meta["ui"]["resourceUri"] == APP_URI
        assert by_name["trace_calls"].meta["ui"]["resourceUri"] == APP_URI
        assert by_name["app_get_graph_slice"].meta["ui"]["visibility"] == ["app"]

        # 2. Verify UI resource returns HTML with exact MCP App MIME type
        res_contents = await mcp.read_resource(APP_URI)
        assert len(res_contents) == 1
        assert res_contents[0].mime_type == "text/html;profile=mcp-app"
        assert "<html" in res_contents[0].content.lower()

        # 3. Index via MCP tool
        idx_res = await mcp.call_tool("index_repository", {"source": str(proj), "name": "MiniCalc"})
        assert not idx_res.is_error
        repo_id = idx_res.structured_content["repository_id"]
        assert idx_res.structured_content["indexed_files"] == 2

        # 4. Call graph & analysis tools
        callers = await mcp.call_tool("get_callers", {"symbol": "add", "repository_id": repo_id, "use_lsp": False})
        assert not callers.is_error
        assert callers.structured_content["n"] >= 1

        impact = await mcp.call_tool("analyze_impact", {"target": "add", "repository_id": repo_id})
        assert not impact.is_error
        assert impact.structured_content["impacted_count"] >= 1
        assert len(impact.structured_content["graph"]["nodes"]) >= 2

        trace = await mcp.call_tool("trace_calls", {"src": "compute", "tgt": "add", "repository_id": repo_id})
        assert not trace.is_error
        assert trace.structured_content["path_count"] >= 1

        # 5. Explorer entrypoint with empty args `{}` (Antigravity requirement)
        explorer = await mcp.call_tool("open_graph_explorer", {})
        assert not explorer.is_error
        assert explorer.structured_content["active_repository_id"] == repo_id
        assert len(explorer.structured_content["graph"]["nodes"]) >= 2

        # 6. Memory round-trip
        rem = await mcp.call_tool(
            "remember",
            {"text": "Always keep add() pure and side-effect free.", "repository_id": repo_id, "tags": ["core"]},
        )
        assert not rem.is_error
        rec = await mcp.call_tool("recall", {"query": "add pure", "repository_id": repo_id})
        assert rec.structured_content["count"] == 1

        # 7. App-only node detail
        detail = await mcp.call_tool(
            "app_get_node_detail",
            {"repository_id": repo_id, "node_id": "file::calc.py"},
        )
        assert not detail.is_error
        assert detail.structured_content["kind"] == "file"
        assert "def add" in detail.structured_content["source"]
    finally:
        await lsp.shutdown_all()
        db.close()
