import { createMemo, createSignal, createUniqueId, For, onSettled, Show } from 'solid-js';

import { buttonClass } from '../chat/WorkspaceShell';
import { allIndexedPdfs, documentNameKey, maxSelectedPdfs, scopeDocumentLabel } from './document-scope';
import type { DocumentScope, ScopeDocument } from './document-scope';
import { useReadyPdfs } from './ready-pdfs';

export default function DocumentScopePicker(props: {
  scope: DocumentScope;
  close: (scope?: DocumentScope) => void;
}) {
  const headingId = createUniqueId();
  const [selected, setSelected] = createSignal<readonly ScopeDocument[]>(() =>
    props.scope.kind === 'selected' ? props.scope.documents : [],
  );
  const library = useReadyPdfs();
  const selectedIds = createMemo(() => new Set(selected().map(({ document_id }) => document_id)));
  const unlisted = createMemo(() => selected().filter(({ document_id }) => !library.listedIds().has(document_id)));
  const namesRequiringIds = createMemo(() => {
    const saved = props.scope.kind === 'selected' ? props.scope.documents : [];
    const names = new Map<string, ScopeDocument['document_id']>();
    const ambiguous = new Set<string>();
    for (const document of [...saved, ...library.ready()]) {
      const name = documentNameKey(document);
      const other = names.get(name);
      if (document.showDocumentId || (other !== undefined && other !== document.document_id)) ambiguous.add(name);
      names.set(name, document.document_id);
    }
    return ambiguous;
  });
  const showId = (document: ScopeDocument) => namesRequiringIds().has(documentNameKey(document));
  let dialog: HTMLDialogElement | undefined;
  let heading: HTMLHeadingElement | undefined;
  let cancelButton: HTMLButtonElement | undefined;

  async function loadMore(trigger: HTMLButtonElement) {
    const startedFocused = document.activeElement === trigger;
    const added = await library.loadNext();
    if (!added || !startedFocused) return;
    requestAnimationFrame(() => {
      if (!dialog?.open || (document.activeElement !== trigger && document.activeElement !== document.body)) return;
      for (const { document_id } of added) {
        const checkbox = document.getElementById(`${headingId}-${document_id}`);
        if (checkbox instanceof HTMLInputElement && !checkbox.disabled) {
          checkbox.focus();
          return;
        }
      }
      if (!trigger.isConnected) cancelButton?.focus();
    });
  }

  onSettled(() => {
    dialog?.showModal();
    heading?.focus();
  });

  function close(scope?: DocumentScope) {
    dialog?.close();
    props.close(scope);
  }

  function toggle(document: ScopeDocument, checked: boolean) {
    setSelected((current) => {
      if (!checked) return current.filter(({ document_id }) => document_id !== document.document_id);
      if (current.length >= maxSelectedPdfs || current.some(({ document_id }) => document_id === document.document_id)) {
        return current;
      }
      return [...current, document];
    });
  }

  function apply() {
    const [first, ...rest] = selected().map((document): ScopeDocument =>
      showId(document) ? { ...document, showDocumentId: true } : document,
    );
    if (first && unlisted().length === 0) close({ kind: 'selected', documents: [first, ...rest] });
  }

  function Choice(props: { document: ScopeDocument; unlisted?: boolean }) {
    const checked = () => selectedIds().has(props.document.document_id);
    return (
      <label class="flex min-h-11 items-center gap-2.5 rounded-lg px-2 py-1.5 text-sm hover:bg-subtle">
        <input
          type="checkbox"
          id={`${headingId}-${props.document.document_id}`}
          class="size-4 shrink-0"
          checked={checked()}
          disabled={!checked() && selected().length >= maxSelectedPdfs}
          onChange={(event) => {
            if (props.unlisted && document.activeElement === event.currentTarget) {
              const next = event.currentTarget.closest('label')?.nextElementSibling?.querySelector('input');
              (next ?? heading)?.focus();
            }
            toggle(props.document, event.currentTarget.checked);
          }}
        />
        <span class="min-w-0 wrap-anywhere">{scopeDocumentLabel(props.document, showId(props.document))}</span>
      </label>
    );
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby={headingId}
      class="m-auto max-h-[85dvh] w-[min(30rem,calc(100%-1.5rem))] overflow-y-auto overscroll-contain scroll-pb-28 rounded-xl border border-line bg-panel p-4 text-ink shadow-xl backdrop:bg-scrim sm:p-5"
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
    >
      <h2 ref={heading} id={headingId} tabindex="-1" class="text-xl font-semibold">Choose PDFs to ask</h2>
      <p class="mt-1 text-sm text-muted">You can select up to {maxSelectedPdfs} PDFs per question.</p>
      <button type="button" class={`${buttonClass} mt-3`} onClick={() => close(allIndexedPdfs)}>Use all indexed PDFs</button>
      <Show when={unlisted().length}>
        <fieldset class="mt-4 min-w-0">
          <legend class="text-sm font-semibold">Selected PDFs outside the ready list</legend>
          <p class="my-1 text-sm text-muted">
            {library.loading() || library.hasNext()
              ? 'Load more PDFs to find them or clear their checkboxes.'
              : 'Clear the checkboxes for PDFs that are unavailable.'}
          </p>
          <For each={unlisted()} keyed={(document) => document.document_id}>
            {(document) => <Choice document={document()} unlisted />}
          </For>
        </fieldset>
      </Show>
      <fieldset class="mt-4 min-w-0">
        <legend class="text-sm font-semibold">Ready PDFs</legend>
        <For each={library.ready()} keyed={(document) => document.document_id}>
          {(document) => <Choice document={document()} />}
        </For>
        <Show when={library.loading()}><p role="status" class="my-2 text-sm text-muted">Loading ready PDFs…</p></Show>
        <Show when={!library.loading() && !library.failed() && library.ready().length === 0}>
          <p class="my-2 text-sm text-muted">{library.hasNext() ? 'No ready PDFs on this page.' : 'No ready PDFs found.'}</p>
        </Show>
        <Show when={library.failed()}>
          <p role="alert" class="mt-2 text-sm text-danger">Could not load ready PDFs.</p>
        </Show>
        <Show when={library.hasNext()}>
          <button type="button" class={`${buttonClass} my-2 aria-disabled:opacity-50`} aria-disabled={library.loading() ? 'true' : undefined}
            onClick={(event) => void loadMore(event.currentTarget)}>
            {library.failed() ? 'Retry loading PDFs' : 'Load more PDFs'}
          </button>
        </Show>
      </fieldset>
      <div class="sticky -bottom-4 mt-3 -mx-4 flex flex-wrap items-center justify-end gap-2 border-t border-line bg-panel px-4 py-3 sm:-bottom-5 sm:-mx-5 sm:px-5">
        <p role="status" class="mr-auto text-sm text-muted">
          {selected().length === 1 ? '1 PDF selected' : `${selected().length} PDFs selected`}
        </p>
        <button ref={cancelButton} type="button" class={buttonClass} onClick={() => close()}>Cancel</button>
        <button type="button" class="min-h-9 rounded-lg bg-accent px-3 py-1.5 text-sm font-semibold text-on-accent hover:bg-accent-hover disabled:bg-subtle disabled:text-soft pointer-coarse:min-h-11"
          disabled={!selected().length || !!unlisted().length} onClick={apply}>Use selected PDFs</button>
      </div>
    </dialog>
  );
}
