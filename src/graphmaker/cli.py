"""Command-line interface for GraphMaker (index, list, stats, compdb, serve)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from graphmaker.config import GraphMakerConfig
from graphmaker.graph import GraphEngine, check_freshness
from graphmaker.indexer import IndexerPipeline
from graphmaker.lsp import generate_compile_commands
from graphmaker.repos.manager import RepoManager
from graphmaker.storage.db import Database
from graphmaker.storage.queries import StorageQueries


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="graphmaker", description="Local-first multi-language code graph tool")
    parser.add_argument("--data-dir", type=str, default=None, help="Override persistent data directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_idx = sub.add_parser("index", help="Index a local folder or Git URL")
    p_idx.add_argument("source", help="Local path or Git URL")
    p_idx.add_argument("--name", default=None)
    p_idx.add_argument("--branch", default=None)
    p_idx.add_argument("--force", action="store_true")

    sub.add_parser("list", help="List indexed repositories")

    p_stats = sub.add_parser("stats", help="Show graph stats for a repository")
    p_stats.add_argument("repository_id", nargs="?", default=None)

    p_compdb = sub.add_parser("compdb", help="Generate compile_commands.json from .sln/.vcxproj")
    p_compdb.add_argument("repo_root", help="Repository root directory")
    p_compdb.add_argument("--out", default=None, help="Output compile_commands.json path")
    p_compdb.add_argument("--sln", default=None)
    p_compdb.add_argument("--config", default="Debug")
    p_compdb.add_argument("--platform", default="x64")
    p_compdb.add_argument("--qt-dir", default=None)

    sub.add_parser("serve", help="Run MCP server over stdio")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    cfg = GraphMakerConfig(data_dir=Path(args.data_dir)) if args.data_dir else GraphMakerConfig()

    if args.cmd == "serve":
        from graphmaker.mcp_server import run_server

        run_server(cfg)
        return

    if args.cmd == "compdb":
        out = Path(args.out) if args.out else Path(args.repo_root) / "compile_commands.json"
        res = generate_compile_commands(
            args.repo_root,
            out,
            sln_path=args.sln,
            configuration=args.config,
            platform=args.platform,
            qt_dir=args.qt_dir,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    with Database(cfg.db_path) as db:
        q = StorageQueries(db)
        if args.cmd == "index":
            pipeline = IndexerPipeline(cfg, db)
            res = pipeline.index_repository(args.source, name=args.name, branch=args.branch, force=args.force)
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif args.cmd == "list":
            print(json.dumps(q.list_repositories(), indent=2, ensure_ascii=False))
        elif args.cmd == "stats":
            mgr = RepoManager(cfg, q)
            repo = mgr.resolve_repository(args.repository_id)
            engine = GraphEngine(db)
            fresh = check_freshness(db, repo)
            print(json.dumps(engine.graph_stats(repo, freshness=fresh), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
