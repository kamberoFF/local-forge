import { createEffect, createMemo, createSignal } from 'solid-js';

import { DocumentApiError, getPagePreview, getPageText } from './api';
import type { DocumentPageReference, PageRange } from './api';

function slicePassage(text: string, range: PageRange | undefined) {
  if (!range) return;
  let start = 0;
  let offset = 0;
  let codePoints = 0;
  for (const character of text) {
    if (codePoints === range.start) start = offset;
    offset += character.length;
    codePoints += 1;
    if (codePoints === range.end) {
      return { before: text.slice(0, start), passage: text.slice(start, offset), after: text.slice(offset) };
    }
  }
}

type PreviewState =
  | { kind: 'loading' | 'missing' | 'failed' }
  | { kind: 'image'; src: string; highlightUnavailable: boolean };

type PageTextState =
  | { kind: 'loading' | 'unavailable' }
  | { kind: 'ready'; text: string };

export function useSourcePreview(source: () => { page: DocumentPageReference; range?: PageRange }) {
  const [attempt, setAttempt] = createSignal(0);
  const [preview, setPreview] = createSignal<PreviewState>({ kind: 'loading' });
  const [decoded, setDecoded] = createSignal(false);
  const [pageText, setPageText] = createSignal<PageTextState>({ kind: 'loading' });
  const image = () => {
    const state = preview();
    if (state.kind === 'image') return state;
  };
  const text = () => {
    const state = pageText();
    if (state.kind === 'ready') return state;
  };
  const passage = createMemo(() => {
    const current = text();
    if (current) return slicePassage(current.text, source().range);
  });
  const description = createMemo(() => {
    const excerpt = passage()?.passage.trim().replace(/\s+/g, ' ');
    if (!excerpt) return;
    const characters = Array.from(excerpt);
    return characters.length > 240 ? `${characters.slice(0, 240).join('')}…` : excerpt;
  });

  createEffect(() => ({ page: source().page, range: source().range, attempt: attempt() }), ({ page, range }) => {
    const controller = new AbortController();
    const { signal } = controller;
    let src: string | undefined;
    void getPagePreview(page, range, signal).then(({ png, highlightUnavailable }) => {
      if (signal.aborted) return;
      src = URL.createObjectURL(png);
      setPreview({ kind: 'image', src, highlightUnavailable });
    }).catch((error: unknown) => {
      if (signal.aborted) return;
      setPreview({ kind: error instanceof DocumentApiError && error.status === 404 ? 'missing' : 'failed' });
    });
    return () => {
      controller.abort();
      if (src !== undefined) URL.revokeObjectURL(src);
    };
  });

  createEffect(() => ({ page: source().page, attempt: attempt() }), ({ page }) => {
    const controller = new AbortController();
    const { signal } = controller;
    void getPageText(page, signal).then((value) => {
      if (!signal.aborted) setPageText({ kind: 'ready', text: value });
    }).catch(() => {
      if (!signal.aborted) setPageText({ kind: 'unavailable' });
    });
    return () => controller.abort();
  });

  function retry() {
    setDecoded(false);
    setPreview({ kind: 'loading' });
    setAttempt((current) => current + 1);
  }

  return {
    kind: () => preview().kind,
    image,
    text,
    textKind: () => pageText().kind,
    passage,
    description,
    decoded,
    decode: () => setDecoded(true),
    failDecode: () => setPreview({ kind: 'failed' }),
    retry,
  };
}
