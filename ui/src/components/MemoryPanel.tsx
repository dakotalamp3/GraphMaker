import React, { useState } from 'react';
import type { MemoryItem } from '../types';

interface MemoryPanelProps {
  repoId: string | null;
  memories: MemoryItem[];
  busy: boolean;
  onSearch: (query: string) => Promise<void>;
  onSave: (text: string, memoryId: string | null, tags: string[], paths: string[], symbols: string[]) => Promise<void>;
  onDelete: (memoryId: string) => Promise<void>;
  onExportMarkdown: () => Promise<string | null>;
}

export const MemoryPanel: React.FC<MemoryPanelProps> = ({
  repoId,
  memories,
  busy,
  onSearch,
  onSave,
  onDelete,
  onExportMarkdown,
}) => {
  const [query, setQuery] = useState('');
  const [editingId, setEditingId] = useState<string | null>(null);
  const [text, setText] = useState('');
  const [tags, setTags] = useState('');
  const [paths, setPaths] = useState('');
  const [symbols, setSymbols] = useState('');
  const [exportedMd, setExportedMd] = useState<string | null>(null);

  if (!repoId) {
    return (
      <div className="gm-empty">
        <strong>Select or index a repository first</strong>
        <span>Repository memory stores local architectural decisions, constraints, and gotchas.</span>
      </div>
    );
  }

  const splitCsv = (raw: string) =>
    raw
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!text.trim()) return;
    await onSave(text.trim(), editingId, splitCsv(tags), splitCsv(paths), splitCsv(symbols));
    setEditingId(null);
    setText('');
    setTags('');
    setPaths('');
    setSymbols('');
  };

  const startEdit = (m: MemoryItem) => {
    setEditingId(m.id);
    setText(m.text);
    setTags(m.tags.join(', '));
    setPaths(m.anchored_paths.join(', '));
    setSymbols(m.anchored_symbols.join(', '));
  };

  const handleExport = async () => {
    const md = await onExportMarkdown();
    if (md) setExportedMd(md);
  };

  return (
    <div className="gm-panel-scroll">
      <form className="gm-card" onSubmit={handleSubmit}>
        <strong>{editingId ? 'Edit Memory Note' : 'Add Repository Memory'}</strong>
        <textarea
          className="gm-textarea"
          rows={3}
          placeholder="Record an architectural decision, convention, or gotcha..."
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <div className="gm-row">
          <input
            className="gm-input"
            style={{ flex: 1 }}
            placeholder="Tags (comma-separated, e.g. qt, architecture)"
            value={tags}
            onChange={(e) => setTags(e.target.value)}
          />
          <input
            className="gm-input"
            style={{ flex: 1 }}
            placeholder="Anchored files (comma-separated)"
            value={paths}
            onChange={(e) => setPaths(e.target.value)}
          />
          <input
            className="gm-input"
            style={{ flex: 1 }}
            placeholder="Anchored symbols (comma-separated)"
            value={symbols}
            onChange={(e) => setSymbols(e.target.value)}
          />
        </div>
        <div className="gm-row">
          <button className="gm-btn primary" type="submit" disabled={busy || !text.trim()}>
            {editingId ? 'Update' : 'Save Memory'}
          </button>
          {editingId && (
            <button
              className="gm-btn"
              type="button"
              onClick={() => {
                setEditingId(null);
                setText('');
                setTags('');
                setPaths('');
                setSymbols('');
              }}
            >
              Cancel
            </button>
          )}
          <div className="gm-spacer" />
          <button className="gm-btn" type="button" onClick={handleExport}>
            Export Markdown
          </button>
        </div>
      </form>

      {exportedMd && (
        <div className="gm-card">
          <div className="gm-row" style={{ justifyContent: 'space-between' }}>
            <strong>Markdown Export (Obsidian-ready)</strong>
            <button className="gm-btn" onClick={() => setExportedMd(null)}>Close</button>
          </div>
          <pre className="gm-code">{exportedMd}</pre>
        </div>
      )}

      <div className="gm-card">
        <div className="gm-row" style={{ justifyContent: 'space-between' }}>
          <strong>Saved Notes ({memories.length})</strong>
          <div className="gm-row">
            <input
              className="gm-input"
              placeholder="Search memory..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && onSearch(query)}
            />
            <button className="gm-btn" onClick={() => onSearch(query)}>Search</button>
          </div>
        </div>

        {memories.length === 0 ? (
          <div className="gm-muted">No memories found for this repository.</div>
        ) : (
          <div className="gm-list">
            {memories.map((m) => (
              <div key={m.id} className="gm-card" style={{ padding: 10 }}>
                <div>{m.text}</div>
                <div className="gm-row" style={{ justifyContent: 'space-between' }}>
                  <div className="gm-row">
                    {m.tags.map((t) => (
                      <span key={t} className="gm-badge info">#{t}</span>
                    ))}
                    {m.anchored_paths.map((p) => (
                      <span key={p} className="gm-badge">{p}</span>
                    ))}
                    {m.anchored_symbols.map((s) => (
                      <span key={s} className="gm-badge">{s}</span>
                    ))}
                  </div>
                  <div className="gm-row">
                    <button className="gm-btn" onClick={() => startEdit(m)}>Edit</button>
                    <button className="gm-btn danger" onClick={() => onDelete(m.id)}>Delete</button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
