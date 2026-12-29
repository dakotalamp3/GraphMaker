-- GraphMaker SQLite Schema (v1)

CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', '1');

CREATE TABLE IF NOT EXISTS repositories (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK(source_type IN ('local', 'git')),
    root_path TEXT NOT NULL,
    remote_url TEXT,
    branch TEXT,
    last_commit_sha TEXT,
    indexed_at TEXT,
    created_at TEXT NOT NULL,
    lsp_config_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id TEXT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    language TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    line_count INTEGER NOT NULL DEFAULT 0,
    is_test INTEGER NOT NULL DEFAULT 0,
    module_name TEXT NOT NULL DEFAULT '',
    UNIQUE(repo_id, rel_path)
);

CREATE INDEX IF NOT EXISTS idx_files_repo ON files(repo_id);
CREATE INDEX IF NOT EXISTS idx_files_repo_lang ON files(repo_id, language);
CREATE INDEX IF NOT EXISTS idx_files_repo_module ON files(repo_id, module_name);

CREATE TABLE IF NOT EXISTS symbols (
    id TEXT PRIMARY KEY,
    repo_id TEXT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    qualified_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    signature TEXT NOT NULL DEFAULT '',
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    parent_symbol_id TEXT,
    docstring TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL DEFAULT '',
    is_test INTEGER NOT NULL DEFAULT 0,
    extra_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_symbols_repo_name ON symbols(repo_id, name);
CREATE INDEX IF NOT EXISTS idx_symbols_repo_qname ON symbols(repo_id, qualified_name);
CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_id);
CREATE INDEX IF NOT EXISTS idx_symbols_parent ON symbols(parent_symbol_id);
CREATE INDEX IF NOT EXISTS idx_symbols_kind ON symbols(repo_id, kind);

CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id TEXT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    src_file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    src_symbol_id TEXT REFERENCES symbols(id) ON DELETE CASCADE,
    dst_file_id INTEGER REFERENCES files(id) ON DELETE SET NULL,
    dst_symbol_id TEXT REFERENCES symbols(id) ON DELETE SET NULL,
    dst_raw_name TEXT NOT NULL,
    edge_type TEXT NOT NULL,
    confidence TEXT NOT NULL DEFAULT 'inferred' CHECK(confidence IN ('lsp', 'resolved', 'inferred')),
    call_line INTEGER,
    extra_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_edges_repo_type ON edges(repo_id, edge_type);
CREATE INDEX IF NOT EXISTS idx_edges_src_symbol ON edges(src_symbol_id);
CREATE INDEX IF NOT EXISTS idx_edges_dst_symbol ON edges(dst_symbol_id);
CREATE INDEX IF NOT EXISTS idx_edges_src_file ON edges(src_file_id);
CREATE INDEX IF NOT EXISTS idx_edges_dst_file ON edges(dst_file_id);
CREATE INDEX IF NOT EXISTS idx_edges_dst_raw ON edges(repo_id, dst_raw_name);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    repo_id TEXT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    anchored_paths_json TEXT NOT NULL DEFAULT '[]',
    anchored_symbols_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'superseded')),
    session_id TEXT NOT NULL DEFAULT '',
    occurred_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memories_repo_status ON memories(repo_id, status);

-- FTS5 full-text indexes (managed transactionally by queries.py)
CREATE VIRTUAL TABLE IF NOT EXISTS symbols_fts USING fts5(
    symbol_id UNINDEXED,
    repo_id UNINDEXED,
    name,
    qualified_name,
    signature,
    docstring,
    rel_path,
    tokenize='unicode61 tokenchars _'
);

CREATE VIRTUAL TABLE IF NOT EXISTS code_fts USING fts5(
    file_id UNINDEXED,
    repo_id UNINDEXED,
    rel_path,
    language UNINDEXED,
    content,
    tokenize='unicode61 tokenchars _'
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    memory_id UNINDEXED,
    repo_id UNINDEXED,
    text,
    tags,
    anchored_paths,
    anchored_symbols,
    tokenize='unicode61 tokenchars _'
);
