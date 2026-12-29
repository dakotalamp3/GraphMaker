"""Stage 1 tests: SQLite schema/FTS5, file walker, and local/Git RepoManager."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from graphmaker.config import GraphMakerConfig
from graphmaker.repos.manager import RepoManager, is_git_url
from graphmaker.repos.walker import walk_repository
from graphmaker.storage.db import Database
from graphmaker.storage.queries import StorageQueries


def test_database_schema_fts_and_cascade(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    with Database(db_path) as db:
        assert db.schema_version() == 1
        q = StorageQueries(db)

        repo = q.upsert_repository(
            repo_id="sample",
            name="sample",
            source_type="local",
            root_path=str(tmp_path),
            created_at="2026-12-29T00:00:00+00:00",
        )
        assert repo.id == "sample"

        fid = q.upsert_file(
            repo_id="sample",
            rel_path="src/widget.cpp",
            language="cpp",
            size_bytes=120,
            mtime_ns=100,
            sha256="abc",
            line_count=5,
            is_test=False,
            module_name="src",
            content="class RatioPanelManager { void setRatio(double r); };",
        )
        q.insert_symbols(
            [
                {
                    "id": "sample::src/widget.cpp::RatioPanelManager",
                    "repo_id": "sample",
                    "file_id": fid,
                    "name": "RatioPanelManager",
                    "qualified_name": "RatioPanelManager",
                    "kind": "class",
                    "signature": "class RatioPanelManager",
                    "start_line": 1,
                    "end_line": 1,
                    "parent_symbol_id": None,
                    "docstring": "Manages touch ratio panels",
                    "visibility": "public",
                    "is_test": 0,
                    "extra_json": "{}",
                    "rel_path": "src/widget.cpp",
                }
            ]
        )

        sym_hits = q.search_symbols_fts("sample", "RatioPanel")
        assert len(sym_hits) == 1
        assert sym_hits[0]["name"] == "RatioPanelManager"

        code_hits = q.search_code_fts("sample", "setRatio")
        assert len(code_hits) == 1
        assert code_hits[0]["rel_path"] == "src/widget.cpp"

        # Cascade delete cleans symbols, files, and FTS tables
        assert q.delete_repository("sample") is True
        assert q.list_repositories() == []
        assert q.search_symbols_fts("sample", "RatioPanel") == []
        assert q.search_code_fts("sample", "setRatio") == []


def test_walker_respects_gitignore_binary_and_incremental(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("ignored_dir/\n*.gen.cpp\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "ignored_dir").mkdir()
    (tmp_path / "tests").mkdir()

    (tmp_path / "src" / "main.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
    (tmp_path / "src" / "dialog.ui").write_text("<ui version='4.0'></ui>\n", encoding="utf-8")
    (tmp_path / "src" / "auto.gen.cpp").write_text("// generated\n", encoding="utf-8")
    (tmp_path / "src" / "binary.cpp").write_bytes(b"\x00\x01\x02binary")
    (tmp_path / "ignored_dir" / "skip.py").write_text("print('skip')\n", encoding="utf-8")
    (tmp_path / "tests" / "test_app.py").write_text("def test_ok(): pass\n", encoding="utf-8")

    # UTF-8 with BOM test (common in MSVC / Qt C++ projects)
    (tmp_path / "src" / "bom_file.h").write_bytes(b"\xef\xbb\xbf#pragma once\nclass Foo {};\n")

    changed, seen = walk_repository(tmp_path)
    rel_paths = sorted(f.rel_path for f in changed)
    assert rel_paths == ["src/bom_file.h", "src/dialog.ui", "src/main.cpp", "tests/test_app.py"]
    assert "src/auto.gen.cpp" not in seen
    assert "ignored_dir/skip.py" not in seen

    by_path = {f.rel_path: f for f in changed}
    assert by_path["src/dialog.ui"].language == "qt_ui"
    assert by_path["src/bom_file.h"].text.startswith("#pragma once")
    assert by_path["tests/test_app.py"].is_test is True
    assert by_path["src/main.cpp"].is_test is False

    # Second walk with existing_mtimes returns 0 changed files
    existing = {f.rel_path: (f.mtime_ns, f.size_bytes, f.sha256) for f in changed}
    changed2, seen2 = walk_repository(tmp_path, existing_mtimes=existing)
    assert changed2 == []
    assert "src/main.cpp" in seen2


def test_repo_manager_local_and_git_url(tmp_path: Path) -> None:
    cfg = GraphMakerConfig(data_dir=tmp_path / "data")
    with Database(cfg.db_path) as db:
        q = StorageQueries(db)
        mgr = RepoManager(cfg, q)

        # 1. Local directory
        local_dir = tmp_path / "my_local_proj"
        local_dir.mkdir()
        (local_dir / "app.py").write_text("def hello(): return 1\n", encoding="utf-8")

        rec = mgr.register_or_update(str(local_dir))
        assert rec.source_type == "local"
        assert Path(rec.root_path) == local_dir.resolve()

        # Re-registering same folder reuses repo_id
        rec_again = mgr.register_or_update(str(local_dir))
        assert rec_again.id == rec.id

        # 2. Git URL via file:// remote
        origin_repo = tmp_path / "origin_git"
        origin_repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=origin_repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=origin_repo, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=origin_repo, check=True)
        (origin_repo / "lib.py").write_text("def v1(): pass\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=origin_repo, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=origin_repo, check=True, capture_output=True)

        remote_url = origin_repo.resolve().as_uri()
        assert is_git_url(remote_url)

        git_rec = mgr.register_or_update(remote_url)
        assert git_rec.source_type == "git"
        assert git_rec.last_commit_sha is not None
        assert (Path(git_rec.root_path) / "lib.py").is_file()

        # Add a second commit to origin and pull via register_or_update
        (origin_repo / "lib2.py").write_text("def v2(): pass\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=origin_repo, check=True)
        subprocess.run(["git", "commit", "-m", "second"], cwd=origin_repo, check=True, capture_output=True)

        git_rec2 = mgr.register_or_update(remote_url)
        assert git_rec2.id == git_rec.id
        assert git_rec2.last_commit_sha != git_rec.last_commit_sha
        assert (Path(git_rec2.root_path) / "lib2.py").is_file()

        # Removing git repo cleans cache dir; removing local repo leaves folder intact
        rem_git = mgr.remove_repository(git_rec.id)
        assert rem_git["removed"] is True
        assert rem_git["cache_removed"] is True
        assert not Path(git_rec.root_path).exists()

        rem_local = mgr.remove_repository(rec.id)
        assert rem_local["removed"] is True
        assert local_dir.exists()
