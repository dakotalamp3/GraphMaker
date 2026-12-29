"""Pluggable LSP server registry and hybrid AST+LSP enrichment manager."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from graphmaker.config import GraphMakerConfig
from graphmaker.graph.traversal import GraphEngine
from graphmaker.lsp.client import LspClient, uri_to_path
from graphmaker.storage.queries import RepoRecord

DEFAULT_LSP_SPECS: dict[str, dict[str, Any]] = {
    "cpp": {"binary": "clangd", "args": ["--background-index"], "language_id": "cpp"},
    "c": {"binary": "clangd", "args": ["--background-index"], "language_id": "c"},
    "python": {"binary": "pyright-langserver", "args": ["--stdio"], "language_id": "python"},
    "typescript": {"binary": "typescript-language-server", "args": ["--stdio"], "language_id": "typescript"},
    "tsx": {"binary": "typescript-language-server", "args": ["--stdio"], "language_id": "typescriptreact"},
    "javascript": {"binary": "typescript-language-server", "args": ["--stdio"], "language_id": "javascript"},
    "go": {"binary": "gopls", "args": [], "language_id": "go"},
    "rust": {"binary": "rust-analyzer", "args": [], "language_id": "rust"},
    "csharp": {"binary": "csharp-ls", "args": [], "language_id": "csharp"},
}


class LspManager:
    """Manages lazy per-(repo, language) LSP clients and merges LSP facts with AST results."""

    def __init__(self, config: GraphMakerConfig) -> None:
        self.config = config
        self._clients: dict[tuple[str, str], LspClient] = {}

    def find_compdb_dir(self, repo: RepoRecord) -> Path | None:
        """Locate compile_commands.json in repo root, build/, or GraphMaker compdb cache."""
        root = Path(repo.root_path)
        custom = repo.lsp_config.get("compile_commands_dir")
        candidates = []
        if custom:
            candidates.append(Path(custom))
        candidates.extend(
            [
                self.config.compdb_dir / repo.id,
                root,
                root / "build",
            ]
        )
        for cand in candidates:
            if (cand / "compile_commands.json").is_file():
                return cand
        return None

    def build_command(self, repo: RepoRecord, language: str) -> tuple[list[str], str] | None:
        custom_cmds = repo.lsp_config.get("servers", {})
        if language in custom_cmds:
            entry = custom_cmds[language]
            return list(entry["command"]), entry.get("language_id", language)

        spec = DEFAULT_LSP_SPECS.get(language)
        if not spec:
            return None
        binary = shutil.which(spec["binary"])
        if not binary:
            return None
        cmd = [binary, *spec["args"]]
        if language in ("c", "cpp"):
            compdb = self.find_compdb_dir(repo)
            if compdb is not None:
                cmd.append(f"--compile-commands-dir={compdb}")
        return cmd, spec["language_id"]

    def status(self, repo: RepoRecord | None = None) -> dict[str, Any]:
        available: dict[str, dict[str, Any]] = {}
        seen_bins: dict[str, str | None] = {}
        for lang, spec in DEFAULT_LSP_SPECS.items():
            b = spec["binary"]
            if b not in seen_bins:
                seen_bins[b] = shutil.which(b)
            available[lang] = {"binary": b, "installed": seen_bins[b] is not None, "path": seen_bins[b]}

        compdb_dir = self.find_compdb_dir(repo) if repo else None
        running = [
            {"repo_id": rid, "language": lang}
            for (rid, lang), cl in self._clients.items()
            if cl.is_running
        ]
        return {
            "available_servers": available,
            "compdb_dir": str(compdb_dir) if compdb_dir else None,
            "has_compile_commands": compdb_dir is not None,
            "running_clients": running,
        }

    async def get_client(self, repo: RepoRecord, language: str) -> tuple[LspClient, str] | None:
        built = self.build_command(repo, language)
        if not built:
            return None
        cmd, lang_id = built
        key = (repo.id, language)
        client = self._clients.get(key)
        if client is None or not client.is_running:
            client = LspClient(cmd, Path(repo.root_path))
            await client.start()
            self._clients[key] = client
        return client, lang_id

    async def enrich_callers(
        self,
        engine: GraphEngine,
        repo: RepoRecord,
        symbol_brief: dict[str, Any],
        ast_result: dict[str, Any],
    ) -> dict[str, Any]:
        """Attempt to enrich AST callers with compiler-accurate LSP incoming calls / references."""
        lang = symbol_brief.get("language", "")
        rel_path = symbol_brief.get("file", "")
        start_line = int(symbol_brief.get("start_line", 1))
        name = symbol_brief.get("name", "")
        abs_file = Path(repo.root_path) / rel_path
        if not abs_file.is_file():
            return ast_result

        try:
            got = await self.get_client(repo, lang)
        except Exception as exc:
            ast_result["lsp"] = {"used": False, "reason": f"lsp_start_failed: {exc}"}
            return ast_result
        if got is None:
            ast_result["lsp"] = {"used": False, "reason": f"no_lsp_binary_for_{lang}"}
            return ast_result

        client, lang_id = got
        # Locate symbol name column on start_line for accurate LSP cursor positioning
        col = 0
        try:
            lines = abs_file.read_text(encoding="utf-8", errors="replace").splitlines()
            if 1 <= start_line <= len(lines):
                idx = lines[start_line - 1].find(name)
                if idx >= 0:
                    col = idx
        except OSError:
            pass

        lsp_callers: list[dict[str, Any]] = []
        root = Path(repo.root_path).resolve()
        try:
            incoming = await client.incoming_calls(abs_file, lang_id, start_line, col)
            for item in incoming:
                frm = item.get("from", {})
                uri = frm.get("uri", "")
                if not uri:
                    continue
                fpath = uri_to_path(uri).resolve()
                try:
                    c_rel = fpath.relative_to(root).as_posix()
                except ValueError:
                    continue
                ranges = item.get("fromRanges") or []
                lines_list = [int(r["start"]["line"]) + 1 for r in ranges if "start" in r]
                lsp_callers.append(
                    {
                        "caller_id": f"{repo.id}::{c_rel}::{frm.get('name', c_rel)}",
                        "caller_name": frm.get("name", c_rel),
                        "caller_kind": "symbol",
                        "file": c_rel,
                        "module": c_rel.split("/", 1)[0] if "/" in c_rel else "(root)",
                        "edge_type": "calls",
                        "confidence": "lsp",
                        "member": None,
                        "is_test": "test" in c_rel.lower(),
                        "call_site": lines_list[0] if lines_list else None,
                        "call_sites": lines_list,
                    }
                )
        except Exception as exc:
            ast_result["lsp"] = {"used": False, "reason": f"lsp_query_failed: {exc}"}
            return ast_result

        # Merge: LSP callers first, plus AST callers not covered by LSP (e.g. Qt .ui / .qrc)
        merged: list[dict[str, Any]] = list(lsp_callers)
        seen_keys = {(c["file"], c.get("call_site")) for c in lsp_callers}
        for ac in ast_result.get("callers", []):
            if (ac["file"], ac.get("call_site")) not in seen_keys:
                merged.append(ac)

        enriched = dict(ast_result)
        enriched["callers"] = merged
        enriched["n"] = len(merged)
        enriched["coverage"] = {
            "status": "lsp_verified",
            "reasons": ["merged_lsp_call_hierarchy_with_ast_and_ui_graph"],
            "lsp_caller_count": len(lsp_callers),
        }
        enriched["lsp"] = {"used": True, "language": lang, "lsp_callers": len(lsp_callers)}
        return enriched

    async def shutdown_all(self) -> None:
        for cl in list(self._clients.values()):
            await cl.shutdown()
        self._clients.clear()
