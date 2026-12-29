import React, { useEffect, useRef } from 'react';
import cytoscape, { type Core, type ElementDefinition } from 'cytoscape';
import type { GraphNode, GraphPayload } from '../types';

const LANG_COLORS: Record<string, string> = {
  cpp: '#4c8dff',
  c: '#5b9bff',
  qt_ui: '#32d583',
  qt_qrc: '#12b76a',
  vs_vcxproj: '#9e77ed',
  vs_sln: '#7f56d9',
  vs_csproj: '#9e77ed',
  python: '#f7b924',
  typescript: '#2e90fa',
  tsx: '#2e90fa',
  javascript: '#f0b90b',
  csharp: '#a855f7',
  go: '#06aed4',
  rust: '#f97316',
  java: '#ef4444',
};

const ROLE_COLORS: Record<string, string> = {
  focus: '#f04438',
  source: '#32d583',
  target: '#f04438',
  impact_1: '#f97066',
  impact_2: '#fdb022',
  impact_3: '#53b1fd',
  caller: '#f79009',
  callee: '#4c8dff',
  dependency: '#4c8dff',
  dependent: '#f79009',
};

function nodeColor(n: GraphNode): string {
  if (n.role && ROLE_COLORS[n.role]) return ROLE_COLORS[n.role];
  if (n.language && LANG_COLORS[n.language]) return LANG_COLORS[n.language];
  return '#4c8dff';
}

interface GraphCanvasProps {
  graph: GraphPayload;
  layoutOverride?: 'cose' | 'breadthfirst' | 'concentric';
  searchQuery: string;
  selectedNodeId: string | null;
  theme: 'light' | 'dark';
  onSelectNode: (node: GraphNode) => void;
}

export const GraphCanvas: React.FC<GraphCanvasProps> = ({
  graph,
  layoutOverride,
  searchQuery,
  selectedNodeId,
  theme,
  onSelectNode,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const cyRef = useRef<Core | null>(null);
  const onSelectRef = useRef(onSelectNode);
  onSelectRef.current = onSelectNode;

  const activeLayout = layoutOverride || graph.layout || 'cose';

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const elements: ElementDefinition[] = [];
    const nodeMap = new Map<string, GraphNode>();

    for (const n of graph.nodes || []) {
      nodeMap.set(n.id, n);
      elements.push({
        group: 'nodes',
        data: {
          ...n,
          bg: nodeColor(n),
          borderCol: n.risk === 'high' ? '#f04438' : n.role === 'focus' ? '#ffffff' : 'rgba(255,255,255,0.22)',
          borderW: n.role === 'focus' || n.risk === 'high' ? 3 : 1.5,
          size: n.role === 'focus' ? 34 : Math.min(36, 18 + Math.sqrt(n.degree || 0) * 3.5),
        },
      });
    }

    for (const e of graph.edges || []) {
      if (nodeMap.has(e.source) && nodeMap.has(e.target)) {
        elements.push({
          group: 'edges',
          data: { ...e },
        });
      }
    }

    const labelColor = theme === 'light' ? '#1d2939' : '#e6eaf2';
    const groupBg = theme === 'light' ? 'rgba(15, 23, 42, 0.04)' : 'rgba(255, 255, 255, 0.03)';
    const groupBorder = theme === 'light' ? 'rgba(15, 23, 42, 0.16)' : 'rgba(255, 255, 255, 0.12)';
    const edgeCol = theme === 'light' ? '#98a2b3' : '#475467';

    const cy = cytoscape({
      container: el,
      elements,
      wheelSensitivity: 0.25,
      style: [
        {
          selector: 'node[?is_group]',
          style: {
            'background-color': groupBg,
            'border-color': groupBorder,
            'border-width': 1,
            'border-style': 'dashed',
            label: 'data(label)',
            color: theme === 'light' ? '#475467' : '#98a2b3',
            'font-size': 10,
            'font-weight': 600,
            'text-valign': 'top',
            'text-halign': 'center',
            'text-margin-y': -4,
            padding: '14px',
            shape: 'round-rectangle',
          },
        },
        {
          selector: 'node[!is_group]',
          style: {
            'background-color': 'data(bg)',
            'border-color': 'data(borderCol)',
            'border-width': 'data(borderW)',
            width: 'data(size)',
            height: 'data(size)',
            label: 'data(label)',
            color: labelColor,
            'font-size': 10,
            'text-valign': 'bottom',
            'text-margin-y': 4,
            'text-max-width': '110px',
            'text-wrap': 'ellipsis',
          },
        },
        {
          selector: 'node:selected',
          style: {
            'border-color': '#4c8dff',
            'border-width': 4,
          },
        },
        {
          selector: 'node.dimmed',
          style: {
            opacity: 0.18,
          },
        },
        {
          selector: 'node.highlighted',
          style: {
            'border-color': '#fdb022',
            'border-width': 4,
            opacity: 1,
          },
        },
        {
          selector: 'edge',
          style: {
            width: 1.5,
            'line-color': edgeCol,
            'target-arrow-color': edgeCol,
            'target-arrow-shape': 'triangle',
            'arrow-scale': 0.8,
            'curve-style': 'bezier',
            opacity: 0.72,
          },
        },
        {
          selector: 'edge[edge_type = "qt_connect"], edge[edge_type = "promotes_class"], edge[edge_type = "uses_widget"]',
          style: {
            'line-color': '#32d583',
            'target-arrow-color': '#32d583',
            'line-style': 'dashed',
          },
        },
        {
          selector: 'edge[edge_type = "inherits"], edge[edge_type = "implements"]',
          style: {
            'line-color': '#9e77ed',
            'target-arrow-color': '#9e77ed',
          },
        },
        {
          selector: 'edge[confidence = "lsp"]',
          style: {
            width: 2.2,
            'line-color': '#4c8dff',
            'target-arrow-color': '#4c8dff',
            opacity: 0.95,
          },
        },
      ],
    });

    cy.on('tap', 'node[!is_group]', (evt) => {
      const data = evt.target.data() as GraphNode;
      onSelectRef.current(data);
    });

    const layoutOpts =
      activeLayout === 'breadthfirst'
        ? { name: 'breadthfirst', directed: true, padding: 28, spacingFactor: 1.25 }
        : activeLayout === 'concentric'
          ? {
              name: 'concentric',
              padding: 28,
              minNodeSpacing: 34,
              concentric: (n: cytoscape.NodeSingular) => {
                const d = Number(n.data('depth') ?? 2);
                return Math.max(1, 5 - d);
              },
              levelWidth: () => 1,
            }
          : {
              name: 'cose',
              animate: false,
              padding: 28,
              nodeRepulsion: () => 6500,
              idealEdgeLength: () => 75,
            };

    if (elements.length > 0) {
      cy.layout(layoutOpts as cytoscape.LayoutOptions).run();
      cy.fit(undefined, 28);
    }

    cyRef.current = cy;
    return () => {
      cy.destroy();
      cyRef.current = null;
    };
  }, [graph, activeLayout, theme]);

  // Live search highlight & fly-to
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.nodes().removeClass('dimmed highlighted');
    const q = searchQuery.trim().toLowerCase();
    if (!q) return;
    const matched = cy.nodes('[!is_group]').filter((n) => {
      const lbl = String(n.data('label') || '').toLowerCase();
      const qn = String(n.data('qualified_name') || '').toLowerCase();
      const fp = String(n.data('file') || '').toLowerCase();
      return lbl.includes(q) || qn.includes(q) || fp.includes(q);
    });
    if (matched.length > 0) {
      cy.nodes('[!is_group]').difference(matched).addClass('dimmed');
      matched.addClass('highlighted');
      cy.animate({ fit: { eles: matched, padding: 60 }, duration: 250 });
    }
  }, [searchQuery]);

  // Sync external selection
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy || !selectedNodeId) return;
    const target = cy.getElementById(selectedNodeId);
    if (target.length > 0) {
      cy.elements().unselect();
      target.select();
    }
  }, [selectedNodeId]);

  const handleZoom = (factor: number) => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.zoom({ level: cy.zoom() * factor, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } });
  };

  const handleFit = () => {
    cyRef.current?.fit(undefined, 28);
  };

  const nonGroupCount = (graph.nodes || []).filter((n) => !n.is_group).length;

  return (
    <div className="gm-canvas-wrap">
      {nonGroupCount === 0 ? (
        <div className="gm-empty">
          <strong>No graph nodes to display</strong>
          <span>Index a local folder or Git repository in the Repositories tab, or broaden filters.</span>
        </div>
      ) : (
        <>
          <div className="gm-legend">
            <span><i className="gm-dot" style={{ background: '#4c8dff' }} />C/C++</span>
            <span><i className="gm-dot" style={{ background: '#32d583' }} />Qt .ui/.qrc</span>
            <span><i className="gm-dot" style={{ background: '#f7b924' }} />Python</span>
            <span><i className="gm-dot" style={{ background: '#2e90fa' }} />JS/TS</span>
            <span><i className="gm-dot" style={{ background: '#a855f7' }} />C#/VS</span>
            <span><i className="gm-dot" style={{ background: '#f04438' }} />Focus / High risk</span>
            <span style={{ opacity: 0.75 }}>({nonGroupCount} nodes, {(graph.edges || []).length} edges)</span>
          </div>
          <div ref={containerRef} style={{ width: '100%', height: '100%' }} />
          <div className="gm-canvas-controls">
            <button className="gm-btn" onClick={() => handleZoom(1.25)} title="Zoom in">+</button>
            <button className="gm-btn" onClick={() => handleZoom(0.8)} title="Zoom out">−</button>
            <button className="gm-btn" onClick={handleFit} title="Fit graph">Fit</button>
          </div>
        </>
      )}
    </div>
  );
};
