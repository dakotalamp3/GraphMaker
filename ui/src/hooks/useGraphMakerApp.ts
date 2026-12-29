import { useCallback, useEffect, useRef, useState } from 'react';
import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';
import { z } from 'zod';
import type { HostCaps } from '../types';

const ToggleAuxPaneSchema = z.object({ isError: z.boolean().optional() }).passthrough();

export function useGraphMakerApp(onToolPayload: (payload: Record<string, unknown>) => void) {
  const appRef = useRef<App | null>(null);
  const payloadCbRef = useRef(onToolPayload);
  payloadCbRef.current = onToolPayload;

  const [connected, setConnected] = useState(false);
  const [loading, setLoading] = useState(false);
  const [theme, setTheme] = useState<'light' | 'dark'>('dark');
  const [caps, setCaps] = useState<HostCaps>({
    serverTools: false,
    message: false,
    updateModelContext: false,
  });

  useEffect(() => {
    const app = new App({ name: 'GraphMaker', version: '0.1.0' }, {});
    appRef.current = app;

    // Register handlers BEFORE connect() so no initial notification is missed
    app.ontoolinput = () => {
      setLoading(true);
    };

    app.ontoolresult = (result) => {
      setLoading(false);
      const sc = result.structuredContent as Record<string, unknown> | undefined;
      if (sc && typeof sc === 'object') {
        payloadCbRef.current(sc);
      }
    };

    app.ontoolcancelled = () => {
      setLoading(false);
    };

    app.onhostcontextchanged = (ctx) => {
      if (ctx.theme) {
        applyDocumentTheme(ctx.theme);
        setTheme(ctx.theme === 'light' ? 'light' : 'dark');
      }
      if (ctx.styles?.variables) {
        applyHostStyleVariables(ctx.styles.variables);
      }
    };

    let alive = true;
    app
      .connect()
      .then(() => {
        if (!alive) return;
        const ctx = app.getHostContext();
        if (ctx?.theme) {
          applyDocumentTheme(ctx.theme);
          setTheme(ctx.theme === 'light' ? 'light' : 'dark');
        }
        if (ctx?.styles?.variables) {
          applyHostStyleVariables(ctx.styles.variables);
        }
        const hostCaps = app.getHostCapabilities();
        setCaps({
          serverTools: Boolean(hostCaps?.serverTools),
          message: Boolean(hostCaps?.message),
          updateModelContext: Boolean(hostCaps?.updateModelContext),
        });
        setConnected(true);
      })
      .catch(() => {
        // Standalone browser preview fallback
        if (alive) setConnected(false);
      });

    return () => {
      alive = false;
    };
  }, []);

  const callTool = useCallback(
    async (name: string, args: Record<string, unknown> = {}): Promise<Record<string, unknown> | null> => {
      const app = appRef.current;
      if (!app) return null;
      const res = await app.callServerTool({ name, arguments: args });
      const sc = res.structuredContent as Record<string, unknown> | undefined;
      if (sc && typeof sc === 'object') return sc;
      return null;
    },
    []
  );

  const openFileInHost = useCallback(async (absPath: string): Promise<boolean> => {
    const app = appRef.current;
    if (!app || !absPath) return false;
    const normalized = absPath.replace(/\\/g, '/');
    const uri = normalized.startsWith('/') ? `file://${normalized}` : `file:///${normalized}`;
    try {
      const resp = await app.request(
        {
          method: 'com.google.antigravity/toggle-aux-pane',
          params: { tabType: 'fileView', uri },
        } as unknown as Parameters<App['request']>[0],
        ToggleAuxPaneSchema
      );
      return !resp.isError;
    } catch {
      return false;
    }
  }, []);

  const attachContext = useCallback(
    async (label: string, text: string): Promise<boolean> => {
      const app = appRef.current;
      if (!app || !caps.updateModelContext) return false;
      try {
        await app.updateModelContext({
          content: [
            {
              type: 'text',
              text,
              _meta: { 'com.google.antigravity/ui': { label } },
            } as never,
          ],
        });
        return true;
      } catch {
        return false;
      }
    },
    [caps.updateModelContext]
  );

  const askAgent = useCallback(
    async (prompt: string): Promise<boolean> => {
      const app = appRef.current;
      if (!app || !caps.message) return false;
      try {
        await app.sendMessage({
          role: 'user',
          content: [{ type: 'text', text: prompt }],
        });
        return true;
      } catch {
        return false;
      }
    },
    [caps.message]
  );

  return {
    connected,
    loading,
    theme,
    caps,
    callTool,
    openFileInHost,
    attachContext,
    askAgent,
  };
}
