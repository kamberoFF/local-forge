import { Title } from '@solidjs/meta';
import { useLocation } from '@solidjs/router';
import type { RouteProps } from '@solidjs/router';
import { createEffect, createMemo, createSignal, onSettled, Show } from 'solid-js';

import { DocumentApiError, getPagePreviewUrl, getPageText, getRangedPagePreview, parseDocumentPage } from '../../../../features/documents/api';
import type { DocumentPageReference, PageRange } from '../../../../features/documents/api';

const rangeOffset = /^[0-9]{1,16}$/;

function parseRange(search: string): PageRange | undefined {
  const query = new URLSearchParams(search);
  const [startValue, extraStart] = query.getAll('start');
  const [endValue, extraEnd] = query.getAll('end');
  if (extraStart !== undefined || extraEnd !== undefined ||
    startValue === undefined || endValue === undefined ||
    !rangeOffset.test(startValue) || !rangeOffset.test(endValue)) return;
  const start = Number(startValue);
  const end = Number(endValue);
  if (Number.isSafeInteger(start) && Number.isSafeInteger(end) && start < end) {
    return { start, end };
  }
}

function slicePassage(text: string, range: PageRange | undefined) {
  if (range === undefined) return;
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

function PassageMark(props: { text: string }) {
  let mark: HTMLElement | undefined;
  onSettled(() => {
    mark?.scrollIntoView({ block: 'center' });
  });
  return <mark ref={mark} class="bg-amber-200 text-slate-950">{props.text}</mark>;
}

function PreviewImage(props: { pageNumber: number; src: string; showFailure: boolean }) {
  const [status, setStatus] = createSignal<'loading' | 'ready' | 'unavailable'>('loading');
  return (
    <>
      <Show when={status() === 'loading'}>
        <p role="status" class="mt-4 text-sm text-slate-600">Loading page preview…</p>
      </Show>
      <Show when={status() !== 'unavailable'}>
        <img
          class="mx-auto mt-6 h-auto max-w-full rounded-md border border-slate-200 bg-white shadow-sm"
          src={props.src}
          alt={`Original PDF page ${props.pageNumber}`}
          onLoad={() => setStatus('ready')}
          onError={() => setStatus('unavailable')}
        />
      </Show>
      <Show when={status() === 'unavailable' && props.showFailure}>
        <Unavailable />
      </Show>
    </>
  );
}

type RangedPreviewState =
  | { kind: 'loading' | 'unavailable' }
  | { kind: 'ready'; src: string; highlightUnavailable: boolean };

function RangedPreview(props: { page: DocumentPageReference; range: PageRange; showFailure: boolean }) {
  const [state, setState] = createSignal<RangedPreviewState>({ kind: 'loading' });
  createEffect(() => ({ page: props.page, range: props.range }), ({ page, range }) => {
    const controller = new AbortController();
    const { signal } = controller;
    let src: string | undefined;
    void getRangedPagePreview(page, range, signal).then(({ png, highlightUnavailable }) => {
      if (signal.aborted) return;
      src = URL.createObjectURL(png);
      setState({ kind: 'ready', src, highlightUnavailable });
    }).catch(() => {
      if (!signal.aborted) setState({ kind: 'unavailable' });
    });
    return () => {
      controller.abort();
      if (src !== undefined) URL.revokeObjectURL(src);
    };
  });
  const preview = () => {
    const value = state();
    if (value.kind === 'ready') return value;
  };
  return (
    <>
      <Show when={state().kind === 'loading'}>
        <p role="status" class="mt-4 text-sm text-slate-600">Loading page preview…</p>
      </Show>
      <Show when={state().kind === 'unavailable' && props.showFailure}><Unavailable /></Show>
      <Show when={preview()} keyed>
        {(value) => (
          <>
            <Show when={value.highlightUnavailable}>
              <p role="status" class="mt-4 text-sm text-slate-600">PDF highlight unavailable.</p>
            </Show>
            <PreviewImage pageNumber={props.page.pageNumber} src={value.src} showFailure={props.showFailure} />
          </>
        )}
      </Show>
    </>
  );
}

function Unavailable(props: { message?: string }) {
  return <p role="alert" class="mt-4 text-sm text-red-700">{props.message ?? 'Page preview unavailable.'}</p>;
}

type PageTextState =
  | { kind: 'loading' | 'missing' | 'unavailable' }
  | { kind: 'ready'; text: string };

function SourcePage(props: { page: DocumentPageReference; range: PageRange | undefined }) {
  const [textState, setTextState] = createSignal<PageTextState>({ kind: 'loading' });
  createEffect(() => props.page, (page) => {
    const controller = new AbortController();
    const { signal } = controller;
    void getPageText(page, signal).then((text) => {
      if (!signal.aborted) setTextState({ kind: 'ready', text });
    }).catch((error: unknown) => {
      if (signal.aborted) return;
      setTextState({ kind: error instanceof DocumentApiError && error.status === 404 ? 'missing' : 'unavailable' });
    });
    return () => controller.abort();
  });

  const extracted = () => {
    const state = textState();
    if (state.kind === 'ready') return state;
  };
  const passage = createMemo(() => {
    const page = extracted();
    if (page) return slicePassage(page.text, props.range);
  });
  const showPreviewFailure = () => textState().kind !== 'loading';

  return (
    <Show when={textState().kind !== 'missing'} fallback={<Unavailable message="Source unavailable." />}>
      <Show when={textState().kind === 'loading'}>
        <p role="status" class="mt-4 text-sm text-slate-600">Loading page text…</p>
      </Show>
      <Show when={textState().kind === 'unavailable'}>
        <Unavailable message="Page text unavailable." />
      </Show>
      <Show when={extracted()} keyed>
        {(page) => (
          <section class="mt-6 rounded-md border border-slate-200 bg-white p-5 sm:p-8" aria-labelledby="text-heading">
            <h2 id="text-heading" class="text-lg font-semibold">Extracted text</h2>
            <pre class="mt-3 whitespace-pre-wrap break-words font-sans leading-relaxed"><Show when={passage()} keyed fallback={page.text}>
              {(parts) => <>{parts.before}<PassageMark text={parts.passage} />{parts.after}</>}
            </Show></pre>
          </section>
        )}
      </Show>
      <Show when={props.range} keyed fallback={
        <PreviewImage pageNumber={props.page.pageNumber} src={getPagePreviewUrl(props.page)} showFailure={showPreviewFailure()} />
      }>
        {(range) => <RangedPreview page={props.page} range={range} showFailure={showPreviewFailure()} />}
      </Show>
    </Show>
  );
}

export default function PagePreview(props: RouteProps<'/documents/:id/pages/:page'>) {
  const location = useLocation();
  const range = createMemo(() => parseRange(location.search));
  const page = createMemo(() => parseDocumentPage(
    props.params.id,
    /^\d+$/.test(props.params.page) ? Number(props.params.page) : undefined,
  ));
  const heading = () => {
    const current = page();
    return current ? `Page ${current.pageNumber}` : 'Page preview';
  };
  return (
    <main class="min-h-screen bg-slate-50 px-4 py-10 text-slate-900 sm:py-16">
      <Title>{`${heading()} | Local Forge`}</Title>
      <div class="mx-auto max-w-5xl">
        <h1 class="text-4xl font-bold tracking-tight">{heading()}</h1>
        <Show when={page()} keyed fallback={<Unavailable />}>
          {(current) => <SourcePage page={current} range={range()} />}
        </Show>
      </div>
    </main>
  );
}
