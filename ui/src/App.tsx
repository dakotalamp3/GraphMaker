import React, { useCallback, useEffect, useState } from 'react';
import { GraphCanvas } from './components/GraphCanvas';
import { MemoryPanel } from './components/MemoryPanel';
import { NodeInspector } from './components/NodeInspector';
import { RepoManager } from './components/RepoManager';
import { useGraphMakerApp } from './hooks/useGraphMakerApp';
import type { GraphNode, GraphPayload, LspStatus, MemoryItem, RepoItem, RepoStats } from './types';

type Tab = 'graph' | 'repos' | 'memory';

const EMPTY_GRAPH: GraphPayload = { mode: 'files', layout: 'cose', nodes: [], edges: [] };

export const App: React.FC = () => {
  const [tab, setTab] = useState<Tab>('graph');
  const [repositories, setRepositories] = useState<RepoItem[]>([]);
  const [activeRepoId, setActiveRepoId] = useState<string | null>(null);
  const [stats, setStats] = useState<RepoStats | null>(null);
  const [lsp, setLsp] = useState<LspStatus | null>(null);
  const [graph, setGraph] = useState<GraphPayload>(EMPTY_GRAPH);
  const [memories, setMemories] = useState<MemoryItem[]>([]);

  // Filters & interactive controls
  const [graphMode, setGraphMode] = useState<'files' | 'symbols'>('files');
  const [layoutOverride, setLayoutOverride] = useState<'cose' | 'breadthfirst' | 'concentric' | ''>('');
  const [moduleFilter, setModuleFilter] = useState('');
  const [langFilter, setLangFilter] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [impactInput, setImpactInput] = useState('');
  const [traceSrc, setTraceSrc] = useState('');
  const [traceTgt, setTraceTgt] = useState('');

  // Inspector & feedback
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [nodeDetail, setNodeDetail] = useState<Record<string, unknown> | null>(null);
  const [inspectorLoading, setInspectorLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  const applyPayload = useCallback((sc: Record<string, unknown>) => {
    if (Array.isArray(sc.repositories)) {
      setRepositories(sc.repositories as RepoItem[]);
    }
    if (typeof sc.active_repository_id === 'string') {
      setActiveRepoId(sc.active_repository_id);
    } else if (typeof sc.repository_id === 'string') {
      setActiveRepoId(sc.repository_id);
    }
    if (sc.stats && typeof sc.stats === 'object') {
      setStats(sc.stats as RepoStats);
    }
    if (sc.lsp && typeof sc.lsp === 'object') {
      setLsp(sc.lsp as LspStatus);
    }
    if (sc.graph && typeof sc.graph === 'object') {
      setGraph(sc.graph as GraphPayload);
      setLayoutOverride('');
    }
    if (Array.isArray(sc.memories)) {
      setMemories(sc.memories as MemoryItem[]);
    }
    if (sc.symbol && typeof sc.symbol === 'object') {
      setNodeDetail({ ...sc, kind: 'symbol' });
    }
    if (sc.view === 'repos' || sc.view === 'memory' || sc.view === 'graph') {
      setTab(sc.view);
    }
  }, []);

  const { connected, loading, theme, caps, callTool, openFileInHost, attachContext, askAgent } =
    useGraphMakerApp(applyPayload);

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 4500);
  };

  const refreshBootstrap = useCallback(
    async (repoId?: string | null) => {
      if (!caps.serverTools) return;
      setBusy(true);
      try {
        const res = await callTool('app_get_bootstrap', repoId ? { repository_id: repoId } : {});
        if (res) applyPayload(res);
      } finally {
        setBusy(false);
      }
    },
    [caps.serverTools, callTool, applyPayload]
  );

  // Auto-bootstrap when opened in global/sidebar mode if no tool result arrived yet
  useEffect(() => {
    if (connected && caps.serverTools && repositories.length === 0 && graph.nodes.length === 0) {
      refreshBootstrap(null);
    }
  }, [connected, caps.serverTools, repositories.length, graph.nodes.length, refreshBootstrap]);

  const loadFilteredSlice = async (
    nextRepoId: string,
    nextMode: 'files' | 'symbols',
    nextMod: string,
    nextLang: string
  ) => {
    setBusy(true);
    try {
      const res = await callTool('app_get_graph_slice', {
        repository_id: nextRepoId,
        mode: nextMode,
        module: nextMod || null,
        language: nextLang || null,
      });
      if (res?.graph) {
        setGraph(res.graph as GraphPayload);
        setLayoutOverride('');
      }
    } finally {
      setBusy(false);
    }
  };

  const handleSelectNodeId = async (nodeId: string) => {
    if (!activeRepoId) return;
    setSelectedNodeId(nodeId);
    setInspectorLoading(true);
    try {
      const res = await callTool('app_get_node_detail', {
        repository_id: activeRepoId,
        node_id: nodeId,
      });
      if (res) setNodeDetail(res);
    } finally {
      setInspectorLoading(false);
    }
  };

  const handleSelectNode = (node: GraphNode) => {
    handleSelectNodeId(node.id);
  };

  const handleRunImpact = async (target: string) => {
    if (!activeRepoId || !target.trim()) return;
    setBusy(true);
    try {
      const res = await callTool('app_run_impact', {
        repository_id: activeRepoId,
        target: target.trim(),
        depth: 2,
      });
      if (res?.graph) {
        setGraph(res.graph as GraphPayload);
        setLayoutOverride('concentric');
        setTab('graph');
        showToast(`Impact for ${target}: ${String(res.impacted_count ?? 0)} impacted symbols`);
      } else if (res?.resolved === 'not_found') {
        showToast(`Symbol or file not found: ${target}`);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleRunTrace = async () => {
    if (!activeRepoId || !traceSrc.trim() || !traceTgt.trim()) return;
    setBusy(true);
    try {
      const res = await callTool('app_run_trace', {
        repository_id: activeRepoId,
        src: traceSrc.trim(),
        tgt: traceTgt.trim(),
      });
      if (res?.graph) {
        setGraph(res.graph as GraphPayload);
        setLayoutOverride('breadthfirst');
        showToast(`Found ${String(res.path_count ?? 0)} call path(s)`);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleIndexRepo = async (source: string, name?: string, branch?: string, force = false) => {
    setBusy(true);
    try {
      const res = await callTool('app_index_repo', {
        source,
        name: name || null,
        branch: branch || null,
        force,
      });
      if (res?.error) {
        showToast(`Index error: ${String(res.error)}`);
      } else if (res?.repository_id) {
        showToast(
          `Indexed ${String(res.name)}: ${String(res.indexed_files)} updated, ${String(res.total_symbols)} symbols (${String(res.elapsed_ms)}ms)`
        );
        await refreshBootstrap(String(res.repository_id));
      }
    } finally {
      setBusy(false);
    }
  };

  const handleRemoveRepo = async (repoId: string) => {
    setBusy(true);
    try {
      await callTool('app_remove_repo', { repository_id: repoId });
      showToast(`Removed ${repoId} from index`);
      await refreshBootstrap(null);
    } finally {
      setBusy(false);
    }
  };

  const handleGenerateCompDb = async (
    repoId: string,
    configuration: string,
    platform: string,
    qtDir?: string
  ) => {
    setBusy(true);
    try {
      const res = await callTool('app_generate_compdb', {
        repository_id: repoId,
        configuration,
        platform,
        qt_dir: qtDir || null,
      });
      if (res?.error) {
        showToast(`CompDB error: ${String(res.error)}`);
      } else {
        showToast(`Generated compile_commands.json (${String(res?.entries_count ?? 0)} entries)`);
        await refreshBootstrap(repoId);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleSearchMemories = async (q: string) => {
    if (!activeRepoId) return;
    setBusy(true);
    try {
      const res = await callTool('app_list_memories', { repository_id: activeRepoId, query: q || null });
      if (Array.isArray(res?.memories)) setMemories(res.memories as MemoryItem[]);
    } finally {
      setBusy(false);
    }
  };

  const handleSaveMemory = async (
    text: string,
    memoryId: string | null,
    tags: string[],
    paths: string[],
    symbols: string[]
  ) => {
    if (!activeRepoId) return;
    setBusy(true);
    try {
      await callTool('app_save_memory', {
        repository_id: activeRepoId,
        text,
        memory_id: memoryId,
        tags,
        paths,
        symbols,
      });
      await handleSearchMemories('');
      showToast(memoryId ? 'Memory updated' : 'Memory saved');
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteMemory = async (memoryId: string) => {
    setBusy(true);
    try {
      await callTool('app_delete_memory', { memory_id: memoryId });
      await handleSearchMemories('');
      showToast('Memory deleted');
    } finally {
      setBusy(false);
    }
  };

  const handleExportMemories = async (): Promise<string | null> => {
    if (!activeRepoId) return null;
    const res = await callTool('app_export_memories', { repository_id: activeRepoId });
    return typeof res?.markdown === 'string' ? res.markdown : null;
  };

  const modules = stats?.modules?.map((m) => m.module) || [];
  const languages = Object.keys(stats?.languages || {});

  return (
    <div className="gm-shell">
      <header className="gm-topbar">
        <div className="gm-brand">
          <span>◈ GraphMaker</span>
        </div>

        <div className="gm-tabs">
          <button className={`gm-tab ${tab === 'graph' ? 'active' : ''}`} onClick={() => setTab('graph')}>
            Graph
          </button>
          <button className={`gm-tab ${tab === 'repos' ? 'active' : ''}`} onClick={() => setTab('repos')}>
            Repos ({repositories.length})
          </button>
          <button className={`gm-tab ${tab === 'memory' ? 'active' : ''}`} onClick={() => setTab('memory')}>
            Memory ({memories.length})
          </button>
        </div>

        {repositories.length > 0 && (
          <select
            className="gm-select"
            value={activeRepoId || ''}
            onChange={(e) => {
              const id = e.target.value;
              setModuleFilter('');
              setLangFilter('');
              setNodeDetail(null);
              refreshBootstrap(id);
            }}
          >
            {repositories.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name} ({r.file_count}f / {r.symbol_count}s)
              </option>
            ))}
          </select>
        )}

        <div className="gm-spacer" />

        {stats?.freshness && (
          <span className={`gm-badge ${stats.freshness.is_fresh ? 'low' : 'medium'}`}>
            {stats.freshness.is_fresh ? 'Fresh' : `${stats.freshness.stale_count} stale`}
          </span>
        )}
        {(loading || busy) && <span className="gm-badge info">Working...</span>}
      </header>

      {toast && (
        <div className="gm-status-toast">
          <span>{toast}</span>
          <button className="gm-btn" onClick={() => setToast(null)}>✕</button>
        </div>
      )}

      {tab === 'graph' && (
        <div className="gm-main">
          <div className="gm-graph-col">
            <div className="gm-filterbar">
              <select
                className="gm-select"
                value={graphMode}
                onChange={(e) => {
                  const m = e.target.value as 'files' | 'symbols';
                  setGraphMode(m);
                  if (activeRepoId) loadFilteredSlice(activeRepoId, m, moduleFilter, langFilter);
                }}
              >
                <option value="files">File Graph</option>
                <option value="symbols">Symbol Graph</option>
              </select>

              <select
                className="gm-select"
                value={layoutOverride || graph.layout}
                onChange={(e) => setLayoutOverride(e.target.value as 'cose' | 'breadthfirst' | 'concentric')}
              >
                <option value="cose">Force (CoSE)</option>
                <option value="breadthfirst">Hierarchy (DAG)</option>
                <option value="concentric">Concentric</option>
              </select>

              {modules.length > 0 && (
                <select
                  className="gm-select"
                  value={moduleFilter}
                  onChange={(e) => {
                    const mod = e.target.value;
                    setModuleFilter(mod);
                    if (activeRepoId) loadFilteredSlice(activeRepoId, graphMode, mod, langFilter);
                  }}
                >
                  <option value="">All modules</option>
                  {modules.map((m) => (
                    <option key={m} value={m}>{m}</option>
                  ))}
                </select>
              )}

              {languages.length > 0 && (
                <select
                  className="gm-select"
                  value={langFilter}
                  onChange={(e) => {
                    const l = e.target.value;
                    setLangFilter(l);
                    if (activeRepoId) loadFilteredSlice(activeRepoId, graphMode, moduleFilter, l);
                  }}
                >
                  <option value="">All languages</option>
                  {languages.map((l) => (
                    <option key={l} value={l}>{l}</option>
                  ))}
                </select>
              )}

              <input
                className="gm-input"
                style={{ width: 150 }}
                placeholder="Filter nodes..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />

              <input
                className="gm-input"
                style={{ width: 140 }}
                placeholder="Impact symbol/file"
                value={impactInput}
                onChange={(e) => setImpactInput(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleRunImpact(impactInput)}
              />
              <button className="gm-btn" onClick={() => handleRunImpact(impactInput)} disabled={!impactInput.trim()}>
                Impact
              </button>

              <input
                className="gm-input"
                style={{ width: 105 }}
                placeholder="Trace src"
                value={traceSrc}
                onChange={(e) => setTraceSrc(e.target.value)}
              />
              <input
                className="gm-input"
                style={{ width: 105 }}
                placeholder="Trace tgt"
                value={traceTgt}
                onChange={(e) => setTraceTgt(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleRunTrace()}
              />
              <button
                className="gm-btn"
                onClick={handleRunTrace}
                disabled={!traceSrc.trim() || !traceTgt.trim()}
              >
                Trace
              </button>
            </div>

            <GraphCanvas
              graph={graph}
              layoutOverride={layoutOverride || undefined}
              searchQuery={searchQuery}
              selectedNodeId={selectedNodeId}
              theme={theme}
              onSelectNode={handleSelectNode}
            />
          </div>

          <NodeInspector
            detail={nodeDetail}
            loading={inspectorLoading}
            caps={caps}
            onClose={() => {
              setNodeDetail(null);
              setSelectedNodeId(null);
            }}
            onInspectNode={handleSelectNodeId}
            onRunImpact={handleRunImpact}
            onOpenFile={async (p) => {
              const ok = await openFileInHost(p);
              if (!ok) showToast(`Path: ${p}`);
            }}
            onAttachContext={async (lbl, txt) => {
              const ok = await attachContext(lbl, txt);
              if (ok) showToast(`Attached "${lbl}" to next chat message`);
            }}
            onAskAgent={async (prompt) => {
              await askAgent(prompt);
            }}
          />
        </div>
      )}

      {tab === 'repos' && (
        <RepoManager
          repositories={repositories}
          activeRepoId={activeRepoId}
          lsp={lsp}
          busy={busy}
          onSelectRepo={(id) => {
            setTab('graph');
            refreshBootstrap(id);
          }}
          onIndexRepo={handleIndexRepo}
          onRemoveRepo={handleRemoveRepo}
          onGenerateCompDb={handleGenerateCompDb}
        />
      )}

      {tab === 'memory' && (
        <MemoryPanel
          repoId={activeRepoId}
          memories={memories}
          busy={busy}
          onSearch={handleSearchMemories}
          onSave={handleSaveMemory}
          onDelete={handleDeleteMemory}
          onExportMarkdown={handleExportMemories}
        />
      )}
    </div>
  );
};
