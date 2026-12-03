import { Title } from '@solidjs/meta';
import { useLocation } from '@solidjs/router';
import type { RouteProps } from '@solidjs/router';
import { createEffect, createMemo, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';

import { DocumentApiError, getDocumentExtraction, getPagePreview, isDocumentId } from '../../../features/documents/api';
import type { DocumentPageReference } from '../../../features/documents/api';
import { previewReturnTarget } from '../../../features/documents/preview-navigation';

type Extraction = Awaited<ReturnType<typeof getDocumentExtraction>>;
type ReaderState =
  | { kind: 'loading' | 'missing' | 'pending' | 'failed' }
  | { kind: 'ready'; extraction: Extraction };

function createPreviewQueue() {
  let tail = Promise.resolve();
  return (page: DocumentPageReference, signal: AbortSignal, needed: () => boolean) => {
    const next = tail.then(() => {
      if (!signal.aborted && needed()) return getPagePreview(page, undefined, signal);
    });
    tail = next.then(() => undefined, () => undefined);
    return next;
  };
}

type ObservePage = (element: HTMLElement, callback: (nearby: boolean) => void) => () => void;

type PageImageProps = {
  page: DocumentPageReference;
  eager: boolean;
  fitPage: boolean;
  observe: ObservePage;
  load: ReturnType<typeof createPreviewQueue>;
};

function PageImage(props: PageImageProps) {
  const [image, setImage] = createSignal<
    { kind: 'waiting' | 'failed' } | { kind: 'image'; url: string }
  >({ kind: 'waiting' });
  const controller = new AbortController();
  const [aspectRatio, setAspectRatio] = createSignal('3 / 4');
  let figure: HTMLElement | undefined;
  let queued = false;
  let nearby = false;
  let selected = false;
  let failed = false;
  let url: string | undefined;

  function releaseDistantImage() {
    if (!nearby && !selected && url) {
      URL.revokeObjectURL(url);
      url = undefined;
      setImage({ kind: 'waiting' });
    }
  }

  function requestImage(page: DocumentPageReference, load: PageImageProps['load'], force = false) {
    if (queued || url || failed) return;
    queued = true;
    const { signal } = controller;
    void load(page, signal, () => nearby || selected || force).then((preview) => {
      if (signal.aborted || !preview || (!nearby && !selected)) return;
      url = URL.createObjectURL(preview.png);
      setImage({ kind: 'image', url });
    }).catch(() => {
      if (!signal.aborted && (nearby || selected)) {
        failed = true;
        setImage({ kind: 'failed' });
      }
    }).finally(() => { queued = false; });
  }

  onSettled(() => {
    const page = props.page;
    const load = props.load;
    const disconnect = figure && props.observe(figure, (visible) => {
      nearby = visible;
      if (visible) requestImage(page, load);
      else releaseDistantImage();
    });
    return () => {
      disconnect?.();
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  });

  createEffect(() => ({ eager: props.eager, page: props.page, load: props.load }), ({ eager, page, load }) => {
    selected = eager;
    if (selected) requestImage(page, load);
    else releaseDistantImage();
  });

  const imageUrl = () => {
    const current = image();
    if (current.kind === 'image') return current.url;
  };

  return (
    <figure ref={figure} class="min-w-0">
      <Switch>
        <Match when={image().kind === 'waiting'}>
          <div style={{ 'aspect-ratio': aspectRatio() }} class={['rounded-sm border border-line bg-panel', {
            'mx-auto max-h-[calc(100cqh-2.5rem)]': props.fitPage,
          }]} aria-hidden="true" />
        </Match>
        <Match when={imageUrl()}>
          {(src) => <img class={['block h-auto rounded-sm border border-line bg-white shadow-sm', props.fitPage
            ? 'mx-auto max-h-[calc(100cqh-2.5rem)] max-w-full object-contain' : 'w-full']}
            src={src()} alt={`Original PDF page ${props.page.pageNumber}`} decoding="async" onLoad={(event) => {
              const { naturalWidth, naturalHeight } = event.currentTarget;
              if (naturalWidth && naturalHeight) setAspectRatio(`${naturalWidth} / ${naturalHeight}`);
            }} />}
        </Match>
        <Match when={image().kind === 'failed'}>
          <div class={['grid aspect-[3/4] content-center justify-items-center gap-3 rounded-sm border border-line bg-panel p-4 text-center', {
            'mx-auto max-h-[calc(100cqh-2.5rem)]': props.fitPage,
          }]}>
            <p class="text-sm text-danger">Page preview unavailable.</p>
            <button type="button" class="rounded-md border border-control px-3 py-2 text-sm font-medium hover:bg-subtle"
              onClick={() => {
                failed = false;
                setImage({ kind: 'waiting' });
                requestImage(props.page, props.load, true);
              }}>Retry page {props.page.pageNumber} preview</button>
          </div>
        </Match>
      </Switch>
    </figure>
  );
}

function visiblePage(pane: HTMLElement) {
  const pages = pane.querySelectorAll<HTMLElement>('[data-reader-page]');
  const top = pane.scrollTop + 40;
  const maxScroll = pane.scrollHeight - pane.clientHeight;
  if (maxScroll > 0 && pane.scrollTop >= maxScroll - 1) return pages.length;
  let left = 0;
  let right = pages.length;
  while (left < right) {
    const middle = Math.floor((left + right) / 2);
    if (pages[middle].offsetTop <= top) left = middle + 1;
    else right = middle;
  }
  return Math.max(1, left);
}

function PagePicker(props: {
  label: string;
  page: number;
  pages: Extraction['pages'];
  onChange: (page: number) => void;
}) {
  return (
    <label class="flex shrink-0 items-center gap-1.5 text-xs font-medium text-muted tabular-nums">
      <span class="sr-only">{props.label}</span>
      <select class="min-h-8 rounded-md border border-control bg-canvas px-2 text-sm text-ink pointer-coarse:min-h-10"
        value={props.page} onChange={(event) => props.onChange(Number(event.currentTarget.value))}>
        <For each={props.pages}>{(page) => <option value={page.pageNumber}>{page.pageNumber}</option>}</For>
      </select>
      <span aria-hidden="true">of {props.pages.length}</span>
    </label>
  );
}

const zoomLevels = ['75%', '100%', '125%', '150%', '200%'] as const;
const pdfZoomLevels = ['Fit width', 'Fit page', '75%', '125%', '150%', '200%'] as const;

function ZoomPicker<Zoom extends string>(props: {
  label: string;
  zoom: Zoom;
  options: readonly Zoom[];
  onChange: (zoom: Zoom) => void;
}) {
  return (
    <select aria-label={props.label} title={props.label}
      class="min-h-8 max-w-26 shrink-0 rounded-md border border-control bg-canvas px-1.5 text-sm text-ink pointer-coarse:min-h-10 sm:px-2"
      value={props.zoom} onChange={(event) => {
        const zoom = props.options.find((option) => option === event.currentTarget.value);
        if (zoom) props.onChange(zoom);
      }}>
      <For each={props.options}>{(zoom) => <option value={zoom}>{zoom}</option>}</For>
    </select>
  );
}

function ReaderPanes(props: { documentId: string; pages: Extraction['pages']; initialPage: number }) {
  const [pdfPage, setPdfPage] = createSignal(() => props.initialPage);
  const [textPage, setTextPage] = createSignal(() => props.initialPage);
  const [pdfZoom, setPdfZoom] = createSignal<(typeof pdfZoomLevels)[number]>('Fit width');
  const [textZoom, setTextZoom] = createSignal<(typeof zoomLevels)[number]>('100%');
  const pdfWidth = () => {
    const zoom = pdfZoom();
    return zoom === 'Fit width' || zoom === 'Fit page' ? '100%' : zoom;
  };
  const [activePane, setActivePane] = createSignal<'pdf' | 'text'>('pdf');
  const loadPreview = createPreviewQueue();
  const observedPages = new Map<Element, (nearby: boolean) => void>();
  let observer: IntersectionObserver | undefined;
  let pdfPane: HTMLDivElement | undefined;
  let textPane: HTMLDivElement | undefined;
  const jumpOffsets = new WeakMap<HTMLElement, number>();

  function jumpToPage(pane: HTMLElement | undefined, page: number, focus = false) {
    const target = pane?.querySelector<HTMLElement>(`[data-reader-page="${page}"]`);
    if (!pane || !target) return;
    pane.scrollTop = Math.max(0, target.offsetTop - 12);
    jumpOffsets.set(pane, pane.scrollTop);
    if (focus) target.focus({ preventScroll: true });
  }

  function updateVisiblePage(pane: HTMLElement, select: (page: number) => void) {
    if (pane.scrollTop === jumpOffsets.get(pane)) return;
    jumpOffsets.delete(pane);
    select(visiblePage(pane));
  }

  const observe: ObservePage = (element, update) => {
    observedPages.set(element, update);
    observer?.observe(element);
    return () => {
      observedPages.delete(element);
      observer?.unobserve(element);
    };
  };

  onSettled(() => {
    if (typeof IntersectionObserver !== 'function' || !pdfPane) return;
    observer = new IntersectionObserver((entries) => {
      for (const entry of entries) observedPages.get(entry.target)?.(entry.isIntersecting);
    }, { root: pdfPane, rootMargin: '350px 0px' });
    for (const element of observedPages.keys()) observer.observe(element);
    return () => observer?.disconnect();
  });

  createEffect(() => props.initialPage, (page) => {
    setPdfPage(page);
    setTextPage(page);
    const frame = requestAnimationFrame(() => {
      jumpToPage(pdfPane, page);
      jumpToPage(textPane, page);
    });
    return () => cancelAnimationFrame(frame);
  });

  function selectPage(view: 'pdf' | 'text', page: number) {
    if (view === 'pdf') {
      setPdfPage(page);
      jumpToPage(pdfPane, page, true);
    } else {
      setTextPage(page);
      jumpToPage(textPane, page, true);
    }
  }

  function changePdfZoom(zoom: (typeof pdfZoomLevels)[number]) {
    const page = pdfPage();
    setPdfZoom(zoom);
    requestAnimationFrame(() => jumpToPage(pdfPane, page));
  }

  function changeTextZoom(zoom: (typeof zoomLevels)[number]) {
    const page = textPage();
    setTextZoom(zoom);
    requestAnimationFrame(() => jumpToPage(textPane, page));
  }

  const paneClass = 'col-start-1 row-start-1 flex min-h-0 min-w-0 flex-col';
  const toolbarClass = 'hidden min-h-11 shrink-0 items-center justify-between gap-2 border-b border-line bg-panel px-3 py-1.5 sm:px-4 @min-[760px]:flex';
  const scrollClass = 'relative min-h-0 flex-1 overflow-y-auto overscroll-contain focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent';

  return (
    <div class="@container flex min-h-0 flex-1 flex-col">
      <div class="flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1 border-b border-line bg-panel px-2 py-1.5 @min-[760px]:hidden">
        <div role="group" aria-label="Reader view" class="grid min-w-0 flex-1 basis-36 grid-cols-2 gap-1">
          <button type="button" aria-controls="pdf-reader" aria-pressed={activePane() === 'pdf' ? 'true' : 'false'} onClick={() => setActivePane('pdf')}
            class="min-h-10 rounded-md px-1 text-sm font-medium hover:bg-subtle aria-pressed:bg-selected aria-pressed:text-accent">PDF</button>
          <button type="button" aria-label="Extracted text" aria-controls="text-reader" aria-pressed={activePane() === 'text' ? 'true' : 'false'} onClick={() => setActivePane('text')}
            class="min-h-10 rounded-md px-1 text-sm font-medium hover:bg-subtle aria-pressed:bg-selected aria-pressed:text-accent">Text</button>
        </div>
        <div class="ml-auto flex items-center gap-2">
          <Show when={activePane() === 'pdf'} fallback={<ZoomPicker label="Text zoom" zoom={textZoom()} options={zoomLevels} onChange={changeTextZoom} />}>
            <ZoomPicker label="PDF zoom" zoom={pdfZoom()} options={pdfZoomLevels} onChange={changePdfZoom} />
          </Show>
          <PagePicker label="Jump to page in current view" page={activePane() === 'pdf' ? pdfPage() : textPage()}
            pages={props.pages} onChange={(page) => selectPage(activePane(), page)} />
        </div>
      </div>
      <div class="grid min-h-0 flex-1 grid-cols-1 grid-rows-1 @min-[760px]:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
        <section class={[paneClass, { 'invisible @min-[760px]:visible': activePane() !== 'pdf' }]}>
          <div class={toolbarClass}>
            <h2 class="truncate text-sm font-semibold">PDF</h2>
            <div class="flex items-center gap-2">
              <ZoomPicker label="PDF zoom" zoom={pdfZoom()} options={pdfZoomLevels} onChange={changePdfZoom} />
              <PagePicker label="Jump to PDF page" page={pdfPage()} pages={props.pages} onChange={(page) => selectPage('pdf', page)} />
            </div>
          </div>
          <div id="pdf-reader" ref={pdfPane} role="region" aria-label="PDF pages" tabindex={0}
            class={`${scrollClass} bg-sidebar p-3 [container-type:size] sm:p-5`}
            onScroll={(event) => updateVisiblePage(event.currentTarget, setPdfPage)}>
            <div class="mx-auto space-y-3" style={{ width: pdfWidth() }}>
              <For each={props.pages}>{(page) => (
                <section tabindex={-1} data-reader-page={page.pageNumber} aria-labelledby={`pdf-page-${page.pageNumber}`}>
                  <h3 id={`pdf-page-${page.pageNumber}`} class="sr-only">Page {page.pageNumber}</h3>
                  <PageImage page={{ documentId: props.documentId, pageNumber: page.pageNumber }}
                    eager={page.pageNumber === pdfPage()} fitPage={pdfZoom() === 'Fit page'} observe={observe} load={loadPreview} />
                </section>
              )}</For>
            </div>
          </div>
        </section>
        <section class={[paneClass, '@min-[760px]:col-start-2 @min-[760px]:border-l @min-[760px]:border-line', {
          'invisible @min-[760px]:visible': activePane() !== 'text',
        }]}>
          <div class={toolbarClass}>
            <h2 class="truncate text-sm font-semibold">Extracted text</h2>
            <div class="flex items-center gap-2">
              <ZoomPicker label="Text zoom" zoom={textZoom()} options={zoomLevels} onChange={changeTextZoom} />
              <PagePicker label="Jump to extracted text page" page={textPage()} pages={props.pages} onChange={(page) => selectPage('text', page)} />
            </div>
          </div>
          <div id="text-reader" ref={textPane} role="region" aria-label="Extracted text" tabindex={0}
            class={`${scrollClass} bg-canvas px-4 sm:px-6`}
            onScroll={(event) => updateVisiblePage(event.currentTarget, setTextPage)}>
            <div style={{ 'font-size': textZoom() }}>
              <For each={props.pages}>{(page) => (
                <section tabindex={-1} data-reader-page={page.pageNumber} aria-labelledby={`text-page-${page.pageNumber}`}
                  class="border-b border-line py-5 last:border-b-0 sm:py-6">
                  <h3 id={`text-page-${page.pageNumber}`} class="mb-3 text-xs font-semibold text-muted">Page {page.pageNumber}</h3>
                  <Show when={page.text.trim()} fallback={<p class="text-sm text-muted">No text was extracted from this page.</p>}>
                    <pre class="font-sans leading-relaxed wrap-anywhere whitespace-pre-wrap">{page.text}</pre>
                  </Show>
                </section>
              )}</For>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}

function DocumentReader(props: { documentId: string }) {
  const location = useLocation();
  const [state, setState] = createSignal<ReaderState>({ kind: 'loading' });
  const [attempt, setAttempt] = createSignal(0);
  const extraction = createMemo(() => {
    const current = state();
    if (current.kind === 'ready') return current.extraction;
  });
  const initialPage = createMemo(() => {
    const value = new URLSearchParams(location.search).get('page');
    const page = value && /^\d+$/.test(value) ? Number(value) : 1;
    return Number.isSafeInteger(page) && page > 0 && page <= (extraction()?.pages.length ?? 0) ? page : 1;
  });
  const returnTarget = createMemo(() => previewReturnTarget(location.hash, props.documentId));
  const title = () => extraction()?.filename || 'PDF preview';

  createEffect(attempt, () => {
    const controller = new AbortController();
    const { signal } = controller;
    setState({ kind: 'loading' });
    void getDocumentExtraction(props.documentId, signal).then((value) => {
      if (!signal.aborted) setState({ kind: 'ready', extraction: value });
    }).catch((error: unknown) => {
      if (signal.aborted) return;
      const status = error instanceof DocumentApiError ? error.status : undefined;
      setState({ kind: status === 404 ? 'missing' : status === 409 ? 'pending' : 'failed' });
    });
    return () => controller.abort();
  });

  let heading: HTMLHeadingElement | undefined;
  onSettled(() => { heading?.focus({ preventScroll: true }); });

  return (
    <main class="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-canvas text-ink">
      <Title>{title()} | Local Forge</Title>
      <header class="shrink-0 border-b border-line bg-panel px-4 py-2.5 sm:px-5">
        <a class="inline-flex min-h-7 items-center gap-1.5 rounded text-sm font-semibold text-accent hover:underline"
          href={returnTarget().href} rel={returnTarget().external ? 'external' : undefined}>
          <span aria-hidden="true">←</span> {returnTarget().label}
        </a>
        <h1 ref={heading} tabindex={-1} title={title()} class="min-w-0 truncate text-lg font-semibold sm:text-xl">{title()}</h1>
      </header>
      <Show when={extraction()} keyed fallback={
        <div class="p-4 sm:p-5">
          <Switch>
            <Match when={state().kind === 'loading'}><p role="status" class="text-sm text-muted">Loading document…</p></Match>
            <Match when={state().kind === 'missing'}><p role="alert" class="text-sm text-danger">Document unavailable.</p></Match>
            <Match when={state().kind === 'pending' || state().kind === 'failed'}>
              <p role="alert" class="text-sm text-danger">
                {state().kind === 'pending' ? 'Extracted text is not available yet.' : 'Could not open this document.'}
              </p>
              <button type="button" class="mt-3 min-h-9 rounded-md border border-control px-3 py-1.5 text-sm font-medium hover:bg-subtle"
                onClick={() => setAttempt((previous) => previous + 1)}>Retry document</button>
            </Match>
          </Switch>
        </div>
      }>
        {(current) => <ReaderPanes documentId={props.documentId} pages={current.pages} initialPage={initialPage()} />}
      </Show>
    </main>
  );
}

export default function PdfPreview(props: RouteProps<'/documents/:id'>) {
  const id = createMemo(() => isDocumentId(props.params.id) ? props.params.id : undefined);
  const home = previewReturnTarget('', undefined);
  return (
    <Show when={id()} keyed fallback={
      <main class="space-y-3 p-6">
        <Title>PDF preview | Local Forge</Title>
        <h1 class="text-xl font-semibold">PDF preview</h1>
        <a class="text-sm font-semibold text-accent hover:underline" href={home.href}>{home.label}</a>
        <p role="alert" class="text-sm text-danger">Document unavailable.</p>
      </main>
    }>
      {(documentId) => <DocumentReader documentId={documentId} />}
    </Show>
  );
}
