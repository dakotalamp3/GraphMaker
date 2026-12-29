"""Stage 3 tests: incremental indexer, cross-file graph engine, impact/trace/explore/search, and memory."""

from __future__ import annotations

import os
import time
from pathlib import Path

from graphmaker.config import GraphMakerConfig
from graphmaker.graph import (
    GraphEngine,
    analyze_impact,
    check_freshness,
    explore_code,
    query_graph,
    rank_files,
    search_code,
)
from graphmaker.indexer import IndexerPipeline
from graphmaker.memory import MemoryStore
from graphmaker.storage.db import Database
from graphmaker.storage.queries import StorageQueries


def _create_sample_project(root: Path) -> None:
    (root / "ui_core").mkdir(parents=True)
    (root / "regscheme").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)

    (root / "ui_core" / "NumericUpDown.h").write_text(
        """#pragma once
class NumericUpDown {
public:
    void setValue(double v);
    double value() const;
};
""",
        encoding="utf-8",
    )
    (root / "ui_core" / "NumericUpDown.cpp").write_text(
        """#include "NumericUpDown.h"
void NumericUpDown::setValue(double v) {
    applyBounds(v);
}
void applyBounds(double v) {}
""",
        encoding="utf-8",
    )
    (root / "regscheme" / "FarPanel.ui").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<ui version="4.0">
 <class>FarPanel</class>
 <widget class="QWidget" name="FarPanel">
  <widget class="NumericUpDown" name="gainSpin"/>
 </widget>
 <customwidgets>
  <customwidget>
   <class>NumericUpDown</class>
   <extends>QWidget</extends>
   <header>ui_core/NumericUpDown.h</header>
  </customwidget>
 </customwidgets>
</ui>
""",
        encoding="utf-8",
    )
    (root / "regscheme" / "FarPanel.cpp").write_text(
        """#include "ui_core/NumericUpDown.h"

class FarPanel {
public:
    void loadDefaults();
    void applyGain(double g);
};

void FarPanel::loadDefaults() {
    applyGain(1.5);
}

void FarPanel::applyGain(double g) {
    NumericUpDown spin;
    spin.setValue(g);
}
""",
        encoding="utf-8",
    )
    (root / "tests" / "test_far_panel.cpp").write_text(
        """#include "regscheme/FarPanel.cpp"
TEST(FarPanelTest, LoadDefaultsWorks) {
    FarPanel p;
    p.loadDefaults();
}
""",
        encoding="utf-8",
    )


def test_indexer_graph_algorithms_and_incremental_updates(tmp_path: Path) -> None:
    proj = tmp_path / "sample_cpp_qt"
    _create_sample_project(proj)

    cfg = GraphMakerConfig(data_dir=tmp_path / "gm_data")
    with Database(cfg.db_path) as db:
        pipeline = IndexerPipeline(cfg, db)
        q = StorageQueries(db)
        engine = GraphEngine(db)

        # 1. Initial full index
        res = pipeline.index_repository(str(proj), name="SampleQt")
        repo_id = res["repository_id"]
        assert res["indexed_files"] == 5
        assert res["total_symbols"] >= 8
        assert res["resolution"]["resolved_file_edges"] >= 3

        repo = q.get_repository(repo_id)
        assert repo is not None

        # 2. Freshness check immediately after index -> fresh
        fresh = check_freshness(db, repo)
        assert fresh["is_fresh"] is True

        # 3. Second incremental index -> 0 files changed
        res2 = pipeline.index_repository(str(proj))
        assert res2["indexed_files"] == 0
        assert res2["skipped_unchanged_files"] == 5

        # 4. Callers of NumericUpDown (should include FarPanel.ui and FarPanel::applyGain)
        callers = engine.get_callers(repo_id, "NumericUpDown", strict_calls=False)
        caller_files = {c["file"] for c in callers["callers"]}
        assert "regscheme/FarPanel.ui" in caller_files
        assert "regscheme/FarPanel.cpp" in caller_files

        # 5. Trace calls: loadDefaults -> applyGain -> setValue -> applyBounds
        trace = engine.trace_calls(repo_id, "FarPanel::loadDefaults", "applyBounds", strict_calls=False)
        assert trace["path_count"] >= 1
        path_names = [step["name"] for step in trace["paths"][0]]
        assert path_names[0] == "loadDefaults"
        assert path_names[-1] == "applyBounds"
        assert len(trace["graph"]["nodes"]) >= 3

        # 6. Impact analysis from NumericUpDown::setValue (depth=2)
        imp = analyze_impact(engine, repo_id, "NumericUpDown::setValue", depth=2, include_risk=True)
        assert imp["impacted_count"] >= 1
        impacted_names = {x["name"] for x in imp["impacted"]}
        assert "applyGain" in impacted_names
        assert imp["hotspots"]
        assert imp["graph"]["mode"] == "impact"

        # 7. Linked tests for FarPanel
        tests = engine.tests_for(repo_id, "FarPanel::loadDefaults")
        assert tests["count"] >= 1
        assert any(t["test_file"] == "tests/test_far_panel.cpp" for t in tests["tests"])

        # 8. File neighbors for FarPanel.ui (includes NumericUpDown.h)
        nb = engine.file_neighbors(repo_id, "regscheme/FarPanel.ui")
        dep_files = {d["file"] for d in nb["dependencies"] if d["file"]}
        assert "ui_core/NumericUpDown.h" in dep_files

        # 9. Explore with intent='change'
        exp = explore_code(engine, repo, symbols=["FarPanel::applyGain"], intent="change")
        assert exp["count"] >= 1

        # 10. FTS5 search_code, rank_files, query_graph, and graph_slice
        sc = search_code(engine, repo_id, "applyBounds")
        assert sc["count"] >= 1
        rf = rank_files(engine, repo_id, "NumericUpDown gain spin value")
        assert rf["count"] >= 1
        qg = query_graph(engine, repo, "how does FarPanel applyGain set NumericUpDown value")
        assert qg["matches"]
        sl = engine.get_graph_slice(repo_id, mode="files")
        assert len(sl["nodes"]) >= 5

        # 11. Incremental edit + delete updates DB cleanly
        target_cpp = proj / "ui_core" / "NumericUpDown.cpp"
        time.sleep(0.02)
        target_cpp.write_text(
            '#include "NumericUpDown.h"\nvoid NumericUpDown::setValue(double v) { clampGain(v); }\nvoid clampGain(double v) {}\n',
            encoding="utf-8",
        )
        os.remove(proj / "tests" / "test_far_panel.cpp")

        stale = check_freshness(db, repo)
        assert stale["is_fresh"] is False
        assert stale["stale_count"] == 1
        assert stale["missing_count"] == 1

        res3 = pipeline.index_repository(str(proj))
        assert res3["indexed_files"] == 1
        assert res3["deleted_files"] == 1
        assert engine.find_symbol(repo_id, "clampGain")["count"] == 1
        assert engine.find_symbol(repo_id, "applyBounds")["count"] == 0


def test_memory_store_remember_recall_crud_and_export(tmp_path: Path) -> None:
    cfg = GraphMakerConfig(data_dir=tmp_path / "gm_mem")
    with Database(cfg.db_path) as db:
        q = StorageQueries(db)
        q.upsert_repository(
            repo_id="work",
            name="work",
            source_type="local",
            root_path=str(tmp_path),
            created_at="2026-12-29T00:00:00+00:00",
        )
        mem = MemoryStore(db)

        m1 = mem.remember(
            "work",
            "Use RatioPanelManager instead of QSplitter in touch mode.",
            tags=["qt", "ui"],
            paths=["regscheme/FarPanel.ui"],
            symbols=["RatioPanelManager"],
        )
        assert m1["deduplicated"] is False

        # Identical note deduplicates
        m1_dup = mem.remember("work", "Use RatioPanelManager instead of QSplitter in touch mode.")
        assert m1_dup["deduplicated"] is True
        assert m1_dup["id"] == m1["id"]

        m2 = mem.remember(
            "work",
            "Never modify ui_tools directly without explicit approval.",
            tags=["rules"],
        )

        # Recall with path anchor boost
        rec = mem.recall("work", "splitter touch layout", paths=["regscheme/FarPanel.ui"])
        assert rec["count"] >= 1
        assert rec["facts"][0]["id"] == m1["id"]

        # Update & export Markdown
        upd = mem.update_memory(m2["id"], tags=["rules", "boundaries"])
        assert "boundaries" in upd["tags"]

        md = mem.export_markdown("work")
        assert "RatioPanelManager" in md
        assert "`#qt`" in md

        # Delete
        assert mem.delete_memory(m1["id"]) is True
        assert len(mem.list_memories("work")) == 1
