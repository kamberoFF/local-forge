import { createMemo, createSignal, onSettled } from 'solid-js';

import { listDocuments } from './api';
import type { ScopeDocument } from './document-scope';

type Page =
  | { kind: 'initial' | 'done' }
  | { kind: 'more'; cursor: string }
  | { kind: 'failed'; cursor: string | null };

export function useReadyPdfs() {
  const controller = new AbortController();
  const [ready, setReady] = createSignal<readonly ScopeDocument[]>([]);
  const [page, setPage] = createSignal<Page>({ kind: 'initial' });
  const [loading, setLoading] = createSignal(true);
  const listedIds = createMemo(() => new Set(ready().map(({ document_id }) => document_id)));
  let inFlight = false;

  async function load(cursor: string | null) {
    const { signal } = controller;
    if (inFlight || signal.aborted) return;
    inFlight = true;
    setLoading(true);
    try {
      const result = await listDocuments(cursor, signal);
      if (signal.aborted) return;
      const seen = new Set(listedIds());
      const added: ScopeDocument[] = [];
      for (const document of result.items) {
        if (document.status !== 'completed' || document.index?.status !== 'ready' || seen.has(document.document_id)) continue;
        const { document_id, filename } = document;
        seen.add(document_id);
        added.push({ document_id, filename });
      }
      setReady((current) => [...current, ...added]);
      setPage(result.next_cursor === null ? { kind: 'done' } : { kind: 'more', cursor: result.next_cursor });
      return added;
    } catch {
      if (!signal.aborted) setPage({ kind: 'failed', cursor });
    } finally {
      inFlight = false;
      if (!signal.aborted) setLoading(false);
    }
  }

  onSettled(() => {
    void load(null);
    return () => controller.abort();
  });

  function loadNext() {
    const next = page();
    if ('cursor' in next) return load(next.cursor);
  }

  return {
    ready, listedIds, loading, loadNext,
    hasNext: () => 'cursor' in page(),
    failed: () => page().kind === 'failed',
  };
}
