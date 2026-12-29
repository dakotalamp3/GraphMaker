"""Links test files and test symbols to the production files/symbols they cover."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from graphmaker.storage.db import Database

_TEST_STEM_STRIP_RE = re.compile(
    r"^(?:test_|spec_)|(?:_test|_tests|_spec|Tests?|Spec)$",
    re.IGNORECASE,
)


def _normalize_stem(rel_path: str) -> str:
    stem = PurePosixPath(rel_path).stem
    return _TEST_STEM_STRIP_RE.sub("", stem).lower()


def link_tests(db: Database, repo_id: str) -> int:
    """Create 'tests' edges from test files/symbols to production targets."""
    conn = db.conn
    with db.transaction() as tx:
        tx.execute(
            "DELETE FROM edges WHERE repo_id = ? AND edge_type = 'tests'",
            (repo_id,),
        )

    # 1. Direct links: any resolved call/import/include from a test file/symbol to a non-test symbol/file
    direct_rows = conn.execute(
        """
        SELECT DISTINCT
            e.src_file_id,
            e.src_symbol_id,
            e.dst_file_id,
            e.dst_symbol_id,
            COALESCE(ds.qualified_name, df.rel_path, e.dst_raw_name) AS target_name,
            e.call_line
        FROM edges e
        JOIN files sf ON sf.id = e.src_file_id
        LEFT JOIN symbols ss ON ss.id = e.src_symbol_id
        LEFT JOIN files df ON df.id = e.dst_file_id
        LEFT JOIN symbols ds ON ds.id = e.dst_symbol_id
        WHERE e.repo_id = ?
          AND (sf.is_test = 1 OR COALESCE(ss.is_test, 0) = 1)
          AND e.edge_type IN ('calls', 'imports', 'includes')
          AND (e.dst_symbol_id IS NOT NULL OR e.dst_file_id IS NOT NULL)
          AND COALESCE(df.is_test, 0) = 0
          AND COALESCE(ds.is_test, 0) = 0
        """,
        (repo_id,),
    ).fetchall()

    new_edges: list[tuple[object, ...]] = []
    seen_pairs: set[tuple[int, str | None, int | None, str | None]] = set()
    for r in direct_rows:
        key = (int(r["src_file_id"]), r["src_symbol_id"], r["dst_file_id"], r["dst_symbol_id"])
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        new_edges.append(
            (
                repo_id,
                int(r["src_file_id"]),
                r["src_symbol_id"],
                r["dst_file_id"],
                r["dst_symbol_id"],
                r["target_name"],
                "tests",
                "resolved",
                r["call_line"],
                '{"via":"direct_reference"}',
            )
        )

    # 2. Filename-convention links (e.g., test_billing.py -> billing.py, MainPanelTests.cpp -> MainPanel.cpp)
    prod_files = conn.execute(
        "SELECT id, rel_path FROM files WHERE repo_id = ? AND is_test = 0",
        (repo_id,),
    ).fetchall()
    test_files = conn.execute(
        "SELECT id, rel_path FROM files WHERE repo_id = ? AND is_test = 1",
        (repo_id,),
    ).fetchall()

    by_stem: dict[str, list[tuple[int, str]]] = {}
    for pf in prod_files:
        st = PurePosixPath(pf["rel_path"]).stem.lower()
        if len(st) >= 3:
            by_stem.setdefault(st, []).append((int(pf["id"]), pf["rel_path"]))

    for tf in test_files:
        tf_id = int(tf["id"])
        norm = _normalize_stem(tf["rel_path"])
        if len(norm) < 3 or norm not in by_stem:
            continue
        for pf_id, pf_path in by_stem[norm]:
            key = (tf_id, None, pf_id, None)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            new_edges.append(
                (
                    repo_id,
                    tf_id,
                    None,
                    pf_id,
                    None,
                    pf_path,
                    "tests",
                    "inferred",
                    None,
                    '{"via":"filename_match"}',
                )
            )

    if new_edges:
        with db.transaction() as tx:
            tx.executemany(
                """
                INSERT INTO edges (
                    repo_id, src_file_id, src_symbol_id, dst_file_id, dst_symbol_id,
                    dst_raw_name, edge_type, confidence, call_line, extra_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                new_edges,
            )
    return len(new_edges)
