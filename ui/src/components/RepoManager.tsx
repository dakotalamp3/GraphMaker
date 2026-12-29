import React, { useState } from 'react';
import type { LspStatus, RepoItem } from '../types';

interface RepoManagerProps {
  repositories: RepoItem[];
  activeRepoId: string | null;
  lsp: LspStatus | null;
  busy: boolean;
  onSelectRepo: (repoId: string) => void;
  onIndexRepo: (source: string, name?: string, branch?: string, force?: boolean) => Promise<void>;
  onRemoveRepo: (repoId: string) => Promise<void>;
  onGenerateCompDb: (repoId: string, config: string, platform: string, qtDir?: string) => Promise<void>;
}

export const RepoManager: React.FC<RepoManagerProps> = ({
  repositories,
  activeRepoId,
  lsp,
  busy,
  onSelectRepo,
  onIndexRepo,
  onRemoveRepo,
  onGenerateCompDb,
}) => {
  const [source, setSource] = useState('');
  const [name, setName] = useState('');
  const [branch, setBranch] = useState('');
  const [qtDir, setQtDir] = useState('');
  const [vsConfig, setVsConfig] = useState('Debug');
  const [vsPlatform, setVsPlatform] = useState('x64');

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!source.trim()) return;
    await onIndexRepo(source.trim(), name.trim() || undefined, branch.trim() || undefined, false);
    setSource('');
    setName('');
    setBranch('');
  };

  return (
    <div className="gm-panel-scroll">
      <form className="gm-card" onSubmit={handleAdd}>
        <strong>Add Local Folder or Git Repository</strong>
        <div className="gm-muted">
          Local folders (SVN / Git / plain directory) are indexed directly from disk with zero cloud upload. Git URLs are cloned to local cache.
        </div>
        <div className="gm-row">
          <input
            className="gm-input"
            style={{ flex: 2, minWidth: 220 }}
            placeholder="/path/to/project or https://github.com/owner/repo"
            value={source}
            onChange={(e) => setSource(e.target.value)}
          />
          <input
            className="gm-input"
            style={{ flex: 1, minWidth: 120 }}
            placeholder="Display name (optional)"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <input
            className="gm-input"
            style={{ width: 110 }}
            placeholder="Branch (Git)"
            value={branch}
            onChange={(e) => setBranch(e.target.value)}
          />
          <button className="gm-btn primary" type="submit" disabled={busy || !source.trim()}>
            {busy ? 'Indexing...' : 'Index'}
          </button>
        </div>
      </form>

      <div className="gm-card">
        <strong>Indexed Repositories ({repositories.length})</strong>
        {repositories.length === 0 ? (
          <div className="gm-muted">No repositories indexed yet.</div>
        ) : (
          <div className="gm-list">
            {repositories.map((r) => (
              <div
                key={r.id}
                className="gm-card"
                style={{
                  borderColor: r.id === activeRepoId ? 'var(--accent)' : undefined,
                  padding: 10,
                }}
              >
                <div className="gm-row" style={{ justifyContent: 'space-between' }}>
                  <div className="gm-row">
                    <strong>{r.name}</strong>
                    <span className="gm-badge info">{r.source_type}</span>
                    {r.branch && <span className="gm-badge">{r.branch}</span>}
                  </div>
                  <div className="gm-row">
                    <button className="gm-btn" onClick={() => onSelectRepo(r.id)}>
                      Open Graph
                    </button>
                    <button
                      className="gm-btn"
                      disabled={busy}
                      onClick={() => onIndexRepo(r.remote_url || r.root_path, r.name, r.branch || undefined, false)}
                    >
                      Re-index
                    </button>
                    <button
                      className="gm-btn"
                      disabled={busy}
                      onClick={() => onIndexRepo(r.remote_url || r.root_path, r.name, r.branch || undefined, true)}
                    >
                      Force
                    </button>
                    <button className="gm-btn danger" disabled={busy} onClick={() => onRemoveRepo(r.id)}>
                      Remove
                    </button>
                  </div>
                </div>
                <div className="gm-muted" style={{ wordBreak: 'break-all' }}>{r.root_path}</div>
                <div className="gm-row">
                  <span className="gm-badge">{r.file_count} files</span>
                  <span className="gm-badge">{r.symbol_count} symbols</span>
                  <span className="gm-badge">{r.edge_count} edges</span>
                  <span className="gm-badge">{r.memory_count} memories</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {activeRepoId && (
        <div className="gm-card">
          <strong>Visual Studio / clangd Precision Setup</strong>
          <div className="gm-muted">
            Generate <code>compile_commands.json</code> from <code>.sln</code> / <code>.vcxproj</code> / <code>.props</code> for compiler-grade C++ call hierarchy via <code>clangd</code>.
          </div>
          <div className="gm-row">
            <select className="gm-select" value={vsConfig} onChange={(e) => setVsConfig(e.target.value)}>
              <option value="Debug">Debug</option>
              <option value="Release">Release</option>
            </select>
            <select className="gm-select" value={vsPlatform} onChange={(e) => setVsPlatform(e.target.value)}>
              <option value="x64">x64</option>
              <option value="Win32">Win32</option>
            </select>
            <input
              className="gm-input"
              style={{ flex: 1, minWidth: 160 }}
              placeholder="QTDIR path (optional, e.g. C:\Qt\5.15.2\msvc2019_64)"
              value={qtDir}
              onChange={(e) => setQtDir(e.target.value)}
            />
            <button
              className="gm-btn"
              disabled={busy}
              onClick={() => onGenerateCompDb(activeRepoId, vsConfig, vsPlatform, qtDir.trim() || undefined)}
            >
              Generate compdb
            </button>
          </div>
          {lsp && (
            <div className="gm-row" style={{ marginTop: 4 }}>
              <span className={`gm-badge ${lsp.has_compile_commands ? 'low' : 'medium'}`}>
                compile_commands.json: {lsp.has_compile_commands ? 'ready' : 'not generated'}
              </span>
              {Object.entries(lsp.available_servers).map(([lang, info]) => (
                <span key={lang} className={`gm-badge ${info.installed ? 'low' : ''}`}>
                  {lang}: {info.binary} {info.installed ? '✓' : '—'}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
