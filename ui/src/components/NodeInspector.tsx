import React from 'react';
import type { HostCaps } from '../types';

interface NodeInspectorProps {
  detail: Record<string, unknown> | null;
  loading: boolean;
  caps: HostCaps;
  onClose: () => void;
  onInspectNode: (nodeId: string) => void;
  onRunImpact: (target: string) => void;
  onOpenFile: (absPath: string) => void;
  onAttachContext: (label: string, text: string) => void;
  onAskAgent: (prompt: string) => void;
}

export const NodeInspector: React.FC<NodeInspectorProps> = ({
  detail,
  loading,
  caps,
  onClose,
  onInspectNode,
  onRunImpact,
  onOpenFile,
  onAttachContext,
  onAskAgent,
}) => {
  if (!detail && !loading) return null;

  const isFile = detail?.kind === 'file';
  const sym = (detail?.symbol as Record<string, unknown> | undefined) || undefined;
  const title = isFile
    ? String(detail?.file || '')
    : String(sym?.qualified_name || sym?.name || detail?.query || 'Node');
  const subtitle = isFile
    ? 'Source File'
    : `${String(sym?.kind || 'symbol')} · ${String(sym?.file || '')}:${String(sym?.start_line || 1)}`;
  const absPath = String(detail?.abs_path || '');
  const source = String(detail?.source || '');
  const callers = (detail?.callers as Array<Record<string, unknown>>) || [];
  const callees = (detail?.callees as Array<Record<string, unknown>>) || [];
  const deps = (detail?.dependencies as Array<Record<string, unknown>>) || [];
  const dependents = (detail?.dependents as Array<Record<string, unknown>>) || [];
  const symbols = (detail?.symbols as Array<Record<string, unknown>>) || [];
  const targetForImpact = isFile ? String(detail?.file || '') : String(sym?.id || title);

  const handleAttach = () => {
    const snippet = source.slice(0, 2500);
    onAttachContext(
      `GraphMaker: ${title}`,
      `Focused node from GraphMaker:\n- Target: ${title}\n- File: ${isFile ? detail?.file : sym?.file}\n\n${snippet}`
    );
  };

  const handleAsk = () => {
    onAskAgent(`Analyze change impact and key dependencies for ${title}`);
  };

  return (
    <aside className="gm-inspector">
      <div className="gm-inspector-header">
        <div className="gm-row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap' }}>
          <strong style={{ wordBreak: 'break-word' }}>{loading ? 'Loading...' : title}</strong>
          <button className="gm-btn" onClick={onClose} title="Close inspector">✕</button>
        </div>
        <div className="gm-muted">{subtitle}</div>
        <div className="gm-row">
          <button className="gm-btn primary" onClick={() => onRunImpact(targetForImpact)}>
            Impact
          </button>
          {absPath && (
            <button className="gm-btn" onClick={() => onOpenFile(absPath)}>
              Open File
            </button>
          )}
          {caps.updateModelContext && (
            <button className="gm-btn" onClick={handleAttach}>
              Attach
            </button>
          )}
          {caps.message && (
            <button className="gm-btn" onClick={handleAsk}>
              Ask Agent
            </button>
          )}
        </div>
      </div>

      <div className="gm-inspector-body">
        {source && (
          <div>
            <div className="gm-muted" style={{ marginBottom: 4 }}>Source</div>
            <pre className="gm-code">{source}</pre>
          </div>
        )}

        {callers.length > 0 && (
          <div>
            <div className="gm-muted" style={{ marginBottom: 4 }}>Callers ({callers.length})</div>
            <div className="gm-list">
              {callers.map((c, idx) => (
                <div
                  key={`${String(c.caller_id)}_${idx}`}
                  className="gm-list-item"
                  onClick={() => onInspectNode(String(c.caller_id))}
                >
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {String(c.caller_name)}
                  </span>
                  <span className="gm-badge">{String(c.confidence || c.edge_type)}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {callees.length > 0 && (
          <div>
            <div className="gm-muted" style={{ marginBottom: 4 }}>Callees ({callees.length})</div>
            <div className="gm-list">
              {callees.map((c, idx) => (
                <div
                  key={`${String(c.id || c.name)}_${idx}`}
                  className="gm-list-item"
                  onClick={() => c.id && onInspectNode(String(c.id))}
                >
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {String(c.name)}
                  </span>
                  <span className="gm-badge">{String(c.edge_type)}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {isFile && symbols.length > 0 && (
          <div>
            <div className="gm-muted" style={{ marginBottom: 4 }}>Symbols ({symbols.length})</div>
            <div className="gm-list">
              {symbols.slice(0, 25).map((s) => (
                <div
                  key={String(s.id)}
                  className="gm-list-item"
                  onClick={() => onInspectNode(String(s.id))}
                >
                  <span>{String(s.qualified_name || s.name)}</span>
                  <span className="gm-badge">{String(s.kind)}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {isFile && deps.length > 0 && (
          <div>
            <div className="gm-muted" style={{ marginBottom: 4 }}>Dependencies ({deps.length})</div>
            <div className="gm-list">
              {deps.slice(0, 25).map((d, i) => (
                <div
                  key={i}
                  className="gm-list-item"
                  onClick={() => d.file && onInspectNode(`file::${String(d.file)}`)}
                >
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {String(d.file || d.raw)}
                  </span>
                  <span className="gm-badge">{d.external ? 'ext' : String(d.edge_type)}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {isFile && dependents.length > 0 && (
          <div>
            <div className="gm-muted" style={{ marginBottom: 4 }}>Dependents ({dependents.length})</div>
            <div className="gm-list">
              {dependents.slice(0, 25).map((d, i) => (
                <div
                  key={i}
                  className="gm-list-item"
                  onClick={() => onInspectNode(`file::${String(d.file)}`)}
                >
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{String(d.file)}</span>
                  <span className="gm-badge">{String(d.edge_type)}</span>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </aside>
  );
};
