"""Stage 4 tests: Visual Studio compile_commands.json generator and async LSP client/manager."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from graphmaker.config import GraphMakerConfig
from graphmaker.graph import GraphEngine
from graphmaker.indexer import IndexerPipeline
from graphmaker.lsp import LspManager, generate_compile_commands
from graphmaker.storage.db import Database
from graphmaker.storage.queries import StorageQueries


def test_vcxproj_to_compdb_with_sln_props_and_conditions(tmp_path: Path) -> None:
    (tmp_path / "Properties").mkdir()
    (tmp_path / "Source_REGSCHEME" / "scheme_ui" / "GeneratedFiles").mkdir(parents=True)
    (tmp_path / "Source_COREQ" / "ui_core").mkdir(parents=True)

    (tmp_path / "Augur.sln").write_text(
        '''Microsoft Visual Studio Solution File, Format Version 12.00
Project("{8BC9CEB8-8B4A-11D0-8D11-00A0C91BC942}") = "scheme_ui", "Source_REGSCHEME\\scheme_ui\\scheme_ui.vcxproj", "{11111111-1111-1111-1111-111111111111}"
EndProject
''',
        encoding="utf-8",
    )

    (tmp_path / "Properties" / "QtCommon.props").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">
  <PropertyGroup>
    <CoreIncludeDir>$(SolutionDir)Source_COREQ</CoreIncludeDir>
  </PropertyGroup>
  <ItemDefinitionGroup>
    <ClCompile>
      <AdditionalIncludeDirectories>$(QTDIR)\\include;$(CoreIncludeDir);%(AdditionalIncludeDirectories)</AdditionalIncludeDirectories>
      <PreprocessorDefinitions>QT_WIDGETS_LIB;UNICODE;%(PreprocessorDefinitions)</PreprocessorDefinitions>
      <LanguageStandard>stdcpp17</LanguageStandard>
    </ClCompile>
  </ItemDefinitionGroup>
</Project>
""",
        encoding="utf-8",
    )

    (tmp_path / "Source_REGSCHEME" / "scheme_ui" / "scheme_ui.vcxproj").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">
  <Import Project="..\\..\\Properties\\QtCommon.props" />
  <ItemDefinitionGroup Condition="'$(Configuration)|$(Platform)'=='Debug|x64'">
    <ClCompile>
      <PreprocessorDefinitions>SCHEME_DEBUG_FLAG;%(PreprocessorDefinitions)</PreprocessorDefinitions>
      <ForcedIncludeFiles>stdafx.h</ForcedIncludeFiles>
    </ClCompile>
  </ItemDefinitionGroup>
  <ItemDefinitionGroup Condition="'$(Configuration)|$(Platform)'=='Release|x64'">
    <ClCompile>
      <PreprocessorDefinitions>SCHEME_RELEASE_ONLY;%(PreprocessorDefinitions)</PreprocessorDefinitions>
    </ClCompile>
  </ItemDefinitionGroup>
  <ItemGroup>
    <ClCompile Include="MainPanel.cpp" />
    <ClCompile Include="FarWidget.cpp" />
  </ItemGroup>
</Project>
""",
        encoding="utf-8",
    )

    out_json = tmp_path / "out" / "compile_commands.json"
    summary = generate_compile_commands(
        tmp_path,
        out_json,
        configuration="Debug",
        platform="x64",
        qt_dir="/opt/Qt/5.15.2",
    )

    assert summary["projects_parsed"] == 1
    assert summary["entries_count"] == 2
    assert summary["unresolved_macros"] == []

    entries = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(entries) == 2
    args0 = entries[0]["arguments"]
    assert "--driver-mode=cl" in args0
    assert "/std:c++17" in args0
    assert "/DQT_WIDGETS_LIB" in args0
    assert "/DSCHEME_DEBUG_FLAG" in args0
    assert "/DSCHEME_RELEASE_ONLY" not in args0
    assert "/FIstdafx.h" in args0
    assert any("Source_COREQ" in a for a in args0)
    assert any("GeneratedFiles" in a for a in args0)
    assert any("/opt/Qt/5.15.2/include" in a for a in args0)


@pytest.mark.asyncio
async def test_lsp_client_and_manager_with_mock_server(tmp_path: Path) -> None:
    # Create a tiny project + mock LSP stdio server script
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "core.cpp").write_text("void helper() {}\n", encoding="utf-8")
    (proj / "caller.cpp").write_text('#include "core.cpp"\nvoid run() { helper(); }\n', encoding="utf-8")
    caller_uri = (proj / "caller.cpp").resolve().as_uri()

    mock_lsp = tmp_path / "mock_lsp.py"
    mock_lsp.write_text(
        f"""import json, sys

def send(obj):
    body = json.dumps(obj).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {{len(body)}}\\r\\n\\r\\n".encode("ascii") + body)
    sys.stdout.buffer.flush()

while True:
    length = 0
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        s = line.decode("ascii").strip()
        if not s:
            break
        if s.lower().startswith("content-length:"):
            length = int(s.split(":", 1)[1].strip())
    msg = json.loads(sys.stdin.buffer.read(length).decode("utf-8"))
    m = msg.get("method")
    mid = msg.get("id")
    if m == "initialize":
        send({{"jsonrpc": "2.0", "id": mid, "result": {{"capabilities": {{"callHierarchyProvider": True}}}}}})
    elif m == "textDocument/prepareCallHierarchy":
        send({{"jsonrpc": "2.0", "id": mid, "result": [{{"name": "helper", "kind": 12, "uri": msg["params"]["textDocument"]["uri"]}}]}})
    elif m == "callHierarchy/incomingCalls":
        send({{"jsonrpc": "2.0", "id": mid, "result": [
            {{"from": {{"name": "lsp_run", "uri": {json.dumps(caller_uri)}}}, "fromRanges": [{{"start": {{"line": 1, "character": 13}}}}]}}
        ]}})
    elif m == "shutdown":
        send({{"jsonrpc": "2.0", "id": mid, "result": None}})
    elif m == "exit":
        sys.exit(0)
""",
        encoding="utf-8",
    )

    cfg = GraphMakerConfig(data_dir=tmp_path / "data")
    with Database(cfg.db_path) as db:
        pipeline = IndexerPipeline(cfg, db)
        q = StorageQueries(db)
        engine = GraphEngine(db)

        idx = pipeline.index_repository(str(proj), name="mockproj")
        repo_id = idx["repository_id"]
        q.update_repository_lsp_config(
            repo_id,
            {"servers": {"cpp": {"command": [sys.executable, str(mock_lsp)], "language_id": "cpp"}}},
        )
        repo = q.get_repository(repo_id)
        assert repo is not None

        ast_callers = engine.get_callers(repo_id, "helper", strict_calls=False)
        lsp_mgr = LspManager(cfg)
        try:
            enriched = await lsp_mgr.enrich_callers(engine, repo, ast_callers["symbol"], ast_callers)
            assert enriched["lsp"]["used"] is True
            assert enriched["coverage"]["status"] == "lsp_verified"
            assert any(c["caller_name"] == "lsp_run" and c["confidence"] == "lsp" for c in enriched["callers"])
        finally:
            await lsp_mgr.shutdown_all()
