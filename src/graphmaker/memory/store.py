"""Local repository memory store (remember / recall / CRUD / Markdown export)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from graphmaker.storage.db import Database
from graphmaker.storage.queries import build_fts_or_query


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _row_to_memory(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "repo_id": row["repo_id"],
        "text": row["text"],
        "tags": json.loads(row["tags_json"] or "[]"),
        "anchored_paths": json.loads(row["anchored_paths_json"] or "[]"),
        "anchored_symbols": json.loads(row["anchored_symbols_json"] or "[]"),
        "status": row["status"],
        "session_id": row["session_id"],
        "occurred_at": row["occurred_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class MemoryStore:
    """Durable local repository memory backed by SQLite + FTS5."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def remember(
        self,
        repo_id: str,
        text: str,
        *,
        tags: list[str] | None = None,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
        session_id: str = "",
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Memory text must not be empty.")
        tags_list = sorted({t.strip() for t in (tags or []) if t.strip()})
        paths_list = sorted({p.strip().replace("\\", "/") for p in (paths or []) if p.strip()})
        syms_list = sorted({s.strip() for s in (symbols or []) if s.strip()})

        # Deduplicate identical active note in the same repository
        existing = self.db.conn.execute(
            "SELECT * FROM memories WHERE repo_id = ? AND text = ? AND status = 'active' LIMIT 1",
            (repo_id, cleaned),
        ).fetchone()
        if existing is not None:
            rec = _row_to_memory(existing)
            rec["deduplicated"] = True
            return rec

        now = _now_iso()
        mem_id = f"mem_{uuid.uuid4().hex[:12]}"
        with self.db.transaction() as tx:
            tx.execute(
                """
                INSERT INTO memories (
                    id, repo_id, text, tags_json, anchored_paths_json,
                    anchored_symbols_json, status, session_id, occurred_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
                """,
                (
                    mem_id,
                    repo_id,
                    cleaned,
                    json.dumps(tags_list, ensure_ascii=False),
                    json.dumps(paths_list, ensure_ascii=False),
                    json.dumps(syms_list, ensure_ascii=False),
                    session_id,
                    occurred_at,
                    now,
                    now,
                ),
            )
            tx.execute(
                """
                INSERT INTO memories_fts (
                    memory_id, repo_id, text, tags, anchored_paths, anchored_symbols
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    mem_id,
                    repo_id,
                    cleaned,
                    " ".join(tags_list),
                    " ".join(paths_list),
                    " ".join(syms_list),
                ),
            )
        row = self.db.conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
        rec = _row_to_memory(row)
        rec["deduplicated"] = False
        return rec

    def recall(
        self,
        repo_id: str,
        query: str,
        *,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
        k: int = 10,
        latest_only: bool = True,
    ) -> dict[str, Any]:
        status_clause = "AND m.status = 'active'" if latest_only else ""
        fts_expr = build_fts_or_query(query, prefix=True)
        norm_paths = {p.strip().replace("\\", "/") for p in (paths or []) if p.strip()}
        norm_syms = {s.strip().lower() for s in (symbols or []) if s.strip()}

        candidates: dict[str, tuple[float, dict[str, Any]]] = {}

        if fts_expr:
            rows = self.db.conn.execute(
                f"""
                SELECT m.*, bm25(memories_fts) AS rank
                FROM memories_fts
                JOIN memories m ON m.id = memories_fts.memory_id
                WHERE memories_fts MATCH ? AND memories_fts.repo_id = ? {status_clause}
                ORDER BY rank
                LIMIT ?
                """,
                (fts_expr, repo_id, max(k * 3, 30)),
            ).fetchall()
            for r in rows:
                rec = _row_to_memory(r)
                # BM25 is negative (more negative = better); convert to positive score
                score = max(0.1, -float(r["rank"]))
                candidates[rec["id"]] = (score, rec)

        # Also pull path/symbol anchored memories even if wording differs from query
        if norm_paths or norm_syms or not candidates:
            all_rows = self.db.conn.execute(
                f"SELECT * FROM memories m WHERE m.repo_id = ? {status_clause} ORDER BY updated_at DESC LIMIT 200",
                (repo_id,),
            ).fetchall()
            for r in all_rows:
                rec = _row_to_memory(r)
                boost = 0.0
                if norm_paths:
                    for ap in rec["anchored_paths"]:
                        if any(p.endswith(ap) or ap.endswith(p) for p in norm_paths):
                            boost += 5.0
                if norm_syms:
                    for asym in rec["anchored_symbols"]:
                        if asym.lower() in norm_syms:
                            boost += 5.0
                if boost > 0:
                    prev_score = candidates[rec["id"]][0] if rec["id"] in candidates else 0.0
                    candidates[rec["id"]] = (prev_score + boost, rec)

        ranked = sorted(
            candidates.values(),
            key=lambda item: (item[0], item[1]["updated_at"]),
            reverse=True,
        )[:k]
        facts = [{**rec, "score": round(score, 3)} for score, rec in ranked]
        return {
            "repository_id": repo_id,
            "query": query,
            "count": len(facts),
            "facts": facts,
        }

    def list_memories(
        self,
        repo_id: str,
        *,
        tag: str | None = None,
        include_superseded: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        status_clause = "" if include_superseded else "AND status = 'active'"
        rows = self.db.conn.execute(
            f"SELECT * FROM memories WHERE repo_id = ? {status_clause} ORDER BY updated_at DESC LIMIT ?",
            (repo_id, limit),
        ).fetchall()
        items = [_row_to_memory(r) for r in rows]
        if tag:
            t_low = tag.strip().lower()
            items = [m for m in items if any(x.lower() == t_low for x in m["tags"])]
        return items

    def update_memory(
        self,
        memory_id: str,
        *,
        text: str | None = None,
        tags: list[str] | None = None,
        paths: list[str] | None = None,
        symbols: list[str] | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        row = self.db.conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        if row is None:
            raise KeyError(f"Memory not found: {memory_id}")
        cur = _row_to_memory(row)
        new_text = text.strip() if text is not None else cur["text"]
        new_tags = sorted({t.strip() for t in tags if t.strip()}) if tags is not None else cur["tags"]
        new_paths = (
            sorted({p.strip().replace("\\", "/") for p in paths if p.strip()})
            if paths is not None
            else cur["anchored_paths"]
        )
        new_syms = sorted({s.strip() for s in symbols if s.strip()}) if symbols is not None else cur["anchored_symbols"]
        new_status = status if status in ("active", "superseded") else cur["status"]
        now = _now_iso()

        with self.db.transaction() as tx:
            tx.execute(
                """
                UPDATE memories
                SET text = ?, tags_json = ?, anchored_paths_json = ?,
                    anchored_symbols_json = ?, status = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_text,
                    json.dumps(new_tags, ensure_ascii=False),
                    json.dumps(new_paths, ensure_ascii=False),
                    json.dumps(new_syms, ensure_ascii=False),
                    new_status,
                    now,
                    memory_id,
                ),
            )
            tx.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
            tx.execute(
                """
                INSERT INTO memories_fts (
                    memory_id, repo_id, text, tags, anchored_paths, anchored_symbols
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    cur["repo_id"],
                    new_text,
                    " ".join(new_tags),
                    " ".join(new_paths),
                    " ".join(new_syms),
                ),
            )
        updated = self.db.conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return _row_to_memory(updated)

    def delete_memory(self, memory_id: str) -> bool:
        with self.db.transaction() as tx:
            tx.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
            cur = tx.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    def export_markdown(self, repo_id: str) -> str:
        """Export active repository memories as Obsidian-compatible Markdown."""
        items = self.list_memories(repo_id, include_superseded=False, limit=500)
        lines = [f"# Repository Memory — `{repo_id}`", ""]
        if not items:
            lines.append("_No active memories recorded yet._")
            return "\n".join(lines)
        for m in items:
            date_str = (m["occurred_at"] or m["created_at"])[:10]
            tags = " ".join(f"`#{t}`" for t in m["tags"])
            header = f"- **[{date_str}]** {tags}".strip()
            lines.append(f"{header} — {m['text']}")
            anchors: list[str] = []
            if m["anchored_paths"]:
                anchors.append("Files: " + ", ".join(f"`{p}`" for p in m["anchored_paths"]))
            if m["anchored_symbols"]:
                anchors.append("Symbols: " + ", ".join(f"`{s}`" for s in m["anchored_symbols"]))
            if anchors:
                lines.append("  - " + " | ".join(anchors))
        return "\n".join(lines) + "\n"
