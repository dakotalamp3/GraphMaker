# GraphMaker Plugin for Antigravity

Local-first multi-language code graph MCP server + interactive MCP App Explorer.

- Indexes **local directories** (SVN, Git, plain folders) without cloud upload and **remote Git URLs** via local cache.
- Supports **C / C++ / Qt** (`.h`, `.cpp`, `.ui`, `.qrc`), **Visual Studio** (`.sln`, `.vcxproj`, `.props`, `.csproj`), **Python**, **JS / TS / TSX**, **C#**, **Go**, **Rust**, and **Java**.
- Optional compiler-grade LSP precision (`clangd` via auto-generated `compile_commands.json` + `pyright`, `typescript-language-server`, `gopls`, `rust-analyzer`, `csharp-ls`).
- Interactive **GraphMaker Explorer** UI inside Antigravity (inline chat, side pane, and full-page sidebar).
