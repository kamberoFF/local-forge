import { For, Show } from 'solid-js';

import { actionClass, ReadinessBadge } from './DocumentControls';
import { DOCUMENT_UNAVAILABLE, documentHref, useDocumentWorkspace } from './document-workspace';
import { completedDocument } from './search-readiness';

export default function DocumentCollection(props: { onSelect: (event: MouseEvent) => void }) {
  const workspace = useDocumentWorkspace();

  return (
    <section aria-labelledby="collection-heading" class="min-w-0">
      <h2 id="collection-heading" class="sr-only">Saved documents</h2>
      <Show when={workspace.page().items.length}>
        <ul class="divide-y divide-line border-y border-line">
          <For each={workspace.page().items} keyed={(document) => document.document_id}>
            {(document) => (
              <li>
                <a
                  class="grid min-h-16 min-w-0 grid-cols-[1fr_auto] items-center gap-2 rounded-lg px-2.5 py-2.5 text-left hover:bg-subtle focus-visible:-outline-offset-2 aria-[current=page]:bg-selected sm:gap-4"
                  href={documentHref(document().document_id)}
                  aria-label={document().filename || 'Uploaded PDF'}
                  aria-current={workspace.selectedId() === document().document_id ? 'page' : undefined}
                  aria-describedby={`document-readiness-${document().document_id}`}
                  data-document-id={document().document_id}
                  noscroll=""
                  onClick={(event) => props.onSelect(event)}
                >
                  <span class="flex min-w-0 items-center gap-2.5">
                    <svg class="size-5 shrink-0 text-accent" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Zm0 0v6h6M8 13h8m-8 4h6" />
                    </svg>
                    <span class="min-w-0">
                      <strong class="block text-sm font-semibold wrap-anywhere sm:text-base">{document().filename || 'Uploaded PDF'}</strong>
                      <Show when={completedDocument(document())}>
                        {(completed) => (
                          <small class="block text-xs text-muted">
                            {completed().page_count} {completed().page_count === 1 ? 'page' : 'pages'}
                          </small>
                        )}
                      </Show>
                    </span>
                  </span>
                  <span id={`document-readiness-${document().document_id}`} class="max-w-34 text-right sm:max-w-44">
                    <ReadinessBadge
                      document={document()}
                      stale={workspace.collectionRefreshError() || (
                        workspace.details().get(document().document_id)?.statusError !== undefined &&
                        workspace.details().get(document().document_id)?.statusError !== DOCUMENT_UNAVAILABLE
                      )}
                    />
                  </span>
                </a>
              </li>
            )}
          </For>
        </ul>
      </Show>
      <div class="mt-3 text-sm text-muted empty:hidden" aria-live="polite">
        <Show when={workspace.loadingCollection()}><p>Loading documents…</p></Show>
        <Show when={workspace.collectionError()}><p class="text-danger">Could not load documents.</p></Show>
        <Show when={workspace.collectionRefreshError()}>
          <p class="text-danger">Could not check library readiness. Last known statuses are stale.</p>
        </Show>
        <Show when={!workspace.loadingCollection() && !workspace.collectionError() && !workspace.page().items.length}>
          <div class="rounded-xl border border-line bg-panel p-6">
            <p class="font-semibold text-ink">No documents yet.</p>
            <p class="mt-1">Upload a PDF to read its text and ask questions about it.</p>
          </div>
        </Show>
      </div>
      <div class="flex flex-wrap gap-2 [&:not(:empty)]:mt-3">
        <Show when={workspace.collectionRefreshError()}>
          <button type="button" class={actionClass} onClick={workspace.refreshLibrary}>Retry library readiness</button>
        </Show>
        <Show when={workspace.collectionError() || workspace.page().next_cursor !== null}>
          <button type="button" class={actionClass} onClick={workspace.loadMore} disabled={workspace.loadingCollection()}>
            {workspace.collectionError() ? 'Retry loading documents' : 'Load more documents'}
          </button>
        </Show>
      </div>
    </section>
  );
}
