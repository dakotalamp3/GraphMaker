export interface GraphNode {
  id: string;
  label: string;
  qualified_name?: string;
  kind: string;
  language?: string;
  file?: string;
  module?: string;
  parent?: string;
  start_line?: number;
  degree?: number;
  symbol_count?: number;
  is_test?: boolean;
  is_group?: boolean;
  role?: string;
  depth?: number;
  risk?: 'high' | 'medium' | 'low';
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  edge_type: string;
  confidence?: string;
  weight?: number;
  call_line?: number | null;
}

export interface GraphPayload {
  mode: string;
  layout: 'cose' | 'breadthfirst' | 'concentric';
  focus_id?: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
  truncated?: boolean;
}

export interface RepoItem {
  id: string;
  name: string;
  source_type: 'local' | 'git';
  root_path: string;
  remote_url?: string | null;
  branch?: string | null;
  last_commit_sha?: string | null;
  indexed_at?: string | null;
  file_count: number;
  symbol_count: number;
  edge_count: number;
  memory_count: number;
}

export interface MemoryItem {
  id: string;
  repo_id: string;
  text: string;
  tags: string[];
  anchored_paths: string[];
  anchored_symbols: string[];
  status: string;
  created_at: string;
  updated_at: string;
}

export interface LspStatus {
  available_servers: Record<string, { binary: string; installed: boolean; path?: string | null }>;
  compdb_dir?: string | null;
  has_compile_commands: boolean;
  running_clients: Array<{ repo_id: string; language: string }>;
}

export interface RepoStats {
  repository_id: string;
  name: string;
  totals: { files: number; symbols: number; edges: number };
  languages: Record<string, number>;
  modules: Array<{ module: string; files: number }>;
  freshness?: {
    is_fresh: boolean;
    stale_count: number;
    missing_count: number;
  };
}

export interface HostCaps {
  serverTools: boolean;
  message: boolean;
  updateModelContext: boolean;
}
