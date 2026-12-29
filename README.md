# GraphMaker

**GraphMaker** is a 100% local-first, multi-language code graph MCP server and interactive Antigravity plugin (a local analogue of Graphify).

Unlike cloud-only code graph services, GraphMaker indexes **local directories** (corporate SVN checkouts, plain folders, local Git repos) directly from disk with zero cloud upload, while also supporting **remote GitHub / GitLab / Git URLs** via a local `git clone` / `git pull` cache.

## Features

- **Multi-language AST + Project Graph (100% offline prebuilt Tree-sitter wheels):**
  - **C / C++ / Qt**: classes, structs, enums, namespaces, out-of-line methods, `#include` graph, `Q_OBJECT`, `signals:` / `slots:`, Qt5 `connect()`, `.ui` forms & `<customwidgets>`, `.qrc` resources.
  - **Visual Studio & .NET**: `.sln`, `.vcxproj`, `.props`, `.csproj` project dependency graph.
  - **Python, JavaScript / TypeScript / TSX, C#, Go, Rust, Java**: classes, interfaces, traits, functions, methods, imports/exports, inheritance, call sites, and test linking.
- **Hybrid Compiler-Grade LSP Layer (Optional):**
  - Built-in **Visual Studio `.sln`/`.vcxproj`/`.props` → `compile_commands.json` generator** (`--driver-mode=cl`, MSBuild conditions, `$(SolutionDir)`, `$(ProjectDir)`, `$(QTDIR)`, PCH, `GeneratedFiles`).
  - Pluggable async LSP client supporting `clangd`, `pyright-langserver`, `typescript-language-server`, `gopls`, `rust-analyzer`, and `csharp-ls`, transparently merging compiler-accurate call hierarchy with the SQLite AST/Qt graph.
- **Fast Search & Local Memory:**
  - SQLite (`WAL`) + `FTS5` (BM25) + graph centrality ranking (`query_graph`, `rank_files`, `search_code`).
  - Durable repository memory (`remember` / `recall`) with file/symbol anchoring and Obsidian-ready Markdown export.
- **Interactive Antigravity MCP App UI:**
  - Works **inline in chat**, in the **side pane (`aux_pane`)**, and **full-page from the left sidebar (`global`)**.
  - Interactive Cytoscape.js canvas (Force / Hierarchical DAG / Concentric Impact layouts, module clustering, zoom/pan, search fly-to), Node/Code Inspector, Open File in Antigravity, Attach to Chat, Ask Agent, Repo Manager, and Memory Manager.

---

## Installation as an Antigravity Plugin

### macOS / Linux

```bash
git clone https://github.com/dakotalamp3/GraphMaker.git
cd GraphMaker
chmod +x scripts/install.sh
./scripts/install.sh          # standalone install into ~/.gemini/config/plugins/graphmaker
# or for active development:
./scripts/install.sh --dev
```

### Windows (PowerShell)

Node.js is **not** required on Windows (the self-contained UI bundle is prebuilt in `src/graphmaker/ui_assets/index.html`). Only **Python 3.10+** is needed:

```powershell
git clone https://github.com/dakotalamp3/GraphMaker.git
cd GraphMaker
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

#### Optional: Enabling `clangd` Precision for Visual Studio C++/Qt Projects on Windows
1. Install **C++ Clang tools for Windows** in Visual Studio Installer (or `winget install LLVM.LLVM`).
2. Build your `Debug|x64` configuration once so Qt `ui_*.h` / `moc_*.cpp` generated headers exist.
3. In GraphMaker's **Repos** tab (or via the `generate_compile_commands` MCP tool), click **Generate compdb** (optionally specifying `QTDIR`).

---

## CLI Usage

```bash
graphmaker index /path/to/local/project --name MyProject
graphmaker index https://github.com/owner/repo
graphmaker list
graphmaker stats MyProject
graphmaker compdb /path/to/vs/solution --config Debug --platform x64 --qt-dir C:\Qt\5.15.2\msvc2019_64
```

---

## Development & Tests

```bash
# Python tests
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v tests/

# Rebuild MCP App UI single-file bundle
npm --prefix ui install
npm --prefix ui run typecheck
npm --prefix ui run build
cp ui/dist/index.html src/graphmaker/ui_assets/index.html
```
