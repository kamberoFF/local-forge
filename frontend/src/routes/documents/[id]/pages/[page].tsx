import { Title } from '@solidjs/meta';
import type { RouteProps } from '@solidjs/router';
import { createMemo, createSignal, Show } from 'solid-js';

import { getPagePreviewUrl, parseDocumentPage } from '../../../../features/documents/api';
import type { DocumentPageReference } from '../../../../features/documents/api';

function PreviewImage(props: { page: DocumentPageReference }) {
  const [status, setStatus] = createSignal<'loading' | 'ready' | 'unavailable'>('loading');
  return (
    <>
      <Show when={status() === 'loading'}>
        <p role="status" class="mt-4 text-sm text-slate-600">Loading page preview…</p>
      </Show>
      <Show when={status() !== 'unavailable'} fallback={<Unavailable />}>
        <img
          class="mx-auto mt-6 h-auto max-w-full rounded-md border border-slate-200 bg-white shadow-sm"
          src={getPagePreviewUrl(props.page)}
          alt={`Original PDF page ${props.page.pageNumber}`}
          onLoad={() => setStatus('ready')}
          onError={() => setStatus('unavailable')}
        />
      </Show>
    </>
  );
}

function Unavailable() {
  return <p role="alert" class="mt-4 text-sm text-red-700">Page preview unavailable.</p>;
}

export default function PagePreview(props: RouteProps<'/documents/:id/pages/:page'>) {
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
          {(current) => <PreviewImage page={current} />}
        </Show>
      </div>
    </main>
  );
}
