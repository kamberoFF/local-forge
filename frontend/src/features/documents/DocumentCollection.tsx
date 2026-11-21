import { For, Show } from 'solid-js';

import type { DocumentPage, DocumentSummary } from './api';

export const statusLabels = {
  pending: 'Pending',
  processing: 'Processing',
  completed: 'Completed',
  failed: 'Failed',
} satisfies Record<DocumentSummary['status'], string>;

function collectionStatus(document: DocumentSummary) {
  const status = statusLabels[document.status];
  if (document.status !== 'completed') return status;
  const pages = document.page_count;
  return `${status} · ${pages} ${pages === 1 ? 'page' : 'pages'}`;
}

export default function DocumentCollection(props: {
  page: DocumentPage;
  loading: boolean;
  loadError: boolean;
  onLoadMore: () => void;
  onSelect: (event: MouseEvent) => void;
}) {
  return (
    <section
      class="mt-5 rounded-2xl border border-slate-200 bg-white p-6 sm:p-8"
      aria-labelledby="collection-heading"
    >
      <h2 id="collection-heading" class="text-xl font-semibold">Saved documents</h2>
      <Show when={props.page.items.length}>
        <ul class="mt-3 divide-y divide-slate-200">
          <For each={props.page.items} keyed={(document) => document.document_id}>
            {(document) => (
              <li class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-3">
                <a
                  class="min-w-0 break-words font-medium text-sky-800 underline aria-[current=page]:font-bold"
                  href={`?document=${document().document_id}`}
                  noscroll=""
                  onClick={(event) => props.onSelect(event)}
                >
                  {document().filename || 'Uploaded PDF'}
                </a>
                <span class="text-sm text-slate-600">
                  {collectionStatus(document())}
                </span>
              </li>
            )}
          </For>
        </ul>
      </Show>
      <div class="mt-3 text-sm text-slate-700" aria-live="polite">
        <Show when={props.loading}><p>Loading documents…</p></Show>
        <Show when={props.loadError}><p>Could not load documents.</p></Show>
        <Show when={!props.loading && !props.loadError && !props.page.items.length}>
          <p>No documents yet.</p>
        </Show>
      </div>
      <Show when={props.loadError || props.page.next_cursor !== null}>
        <button
          type="button"
          class="mt-3 rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold hover:bg-slate-50 disabled:opacity-50"
          onClick={() => props.onLoadMore()}
          disabled={props.loading}
        >
          {props.loadError ? 'Retry loading documents' : 'Load more documents'}
        </button>
      </Show>
    </section>
  );
}
