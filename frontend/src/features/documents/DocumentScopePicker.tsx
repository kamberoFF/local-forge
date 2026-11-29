import { createMemo, createSignal, createUniqueId, For, onSettled, Show } from 'solid-js';

import { buttonClass } from '../chat/WorkspaceShell';
import { listDocuments } from './api';
import { allIndexedPdfs, documentName, maxSelectedPdfs } from './document-scope';
import type { DocumentScope, ScopeDocument } from './document-scope';

export default function DocumentScopePicker(props: {
  scope: DocumentScope;
  close: (scope?: DocumentScope) => void;
}) {
  const headingId = createUniqueId();
  const [selected, setSelected] = createSignal<readonly ScopeDocument[]>(() =>
    props.scope.kind === 'selected' ? props.scope.documents : [],
  );
  const [ready, setReady] = createSignal<readonly ScopeDocument[]>([]);
  const [nextCursor, setNextCursor] = createSignal<string | null>(null);
  const [failed, setFailed] = createSignal<{ cursor: string | null }>();
  const [loading, setLoading] = createSignal(true);
  const controller = new AbortController();
  const listedIds = createMemo(() => new Set(ready().map(({ document_id }) => document_id)));
  const selectedIds = createMemo(() => new Set(selected().map(({ document_id }) => document_id)));
  const unlisted = createMemo(() => selected().filter(({ document_id }) => !listedIds().has(document_id)));
  const nextPage = createMemo(() => failed() ?? (nextCursor() ? { cursor: nextCursor() } : undefined));
  let dialog: HTMLDialogElement | undefined;
  let heading: HTMLHeadingElement | undefined;
  let cancelButton: HTMLButtonElement | undefined;
  let inFlight = false;

  async function loadPage(cursor: string | null, trigger?: HTMLButtonElement) {
    const { signal } = controller;
    if (inFlight || signal.aborted) return;
    inFlight = true;
    setLoading(true);
    try {
      const page = await listDocuments(cursor, signal);
      if (signal.aborted) return;
      const choices = page.items.flatMap((document) =>
        document.status === 'completed' && document.index?.status === 'ready'
          ? [{ document_id: document.document_id, filename: document.filename }] : [],
      );
      const added = choices.filter(({ document_id }) => !listedIds().has(document_id));
      setReady((current) => [...current, ...added]);
      setNextCursor(page.next_cursor);
      setFailed(undefined);
      if (trigger && document.activeElement === trigger) {
        requestAnimationFrame(() => {
          if (signal.aborted || (document.activeElement !== trigger && document.activeElement !== document.body)) return;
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
    } catch {
      if (!signal.aborted) setFailed({ cursor });
    } finally {
      inFlight = false;
      if (!signal.aborted) setLoading(false);
    }
  }

  onSettled(() => {
    dialog?.showModal();
    heading?.focus();
    void loadPage(null);
    return () => controller.abort();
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
    const [first, ...rest] = selected();
    if (first && unlisted().length === 0) close({ kind: 'selected', documents: [first, ...rest] });
  }

  function Choice(props: { document: ScopeDocument; unlisted?: boolean }) {
    const checked = () => selectedIds().has(props.document.document_id);
    return (
      <label class="flex items-start gap-2 rounded-lg p-2 text-sm hover:bg-slate-100">
        <input
          type="checkbox"
          id={`${headingId}-${props.document.document_id}`}
          class="mt-0.5 size-4 shrink-0"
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
        <span class="min-w-0 wrap-break-word">{documentName(props.document)}</span>
      </label>
    );
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby={headingId}
      class="m-auto max-h-[85dvh] w-[min(32rem,calc(100%-1.5rem))] overflow-y-auto overscroll-contain rounded-xl border-0 bg-white p-4 text-slate-900 shadow-xl backdrop:bg-slate-950/40 sm:p-5"
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
    >
      <h2 ref={heading} id={headingId} tabindex="-1" class="text-lg font-bold">Choose PDFs to ask</h2>
      <p class="mt-1 text-sm text-slate-700">Select up to {maxSelectedPdfs} ready PDFs for your next question.</p>
      <button type="button" class={`${buttonClass} mt-3`} onClick={() => close(allIndexedPdfs)}>Use all indexed PDFs</button>
      <Show when={unlisted().length}>
        <fieldset class="mt-4 min-w-0">
          <legend class="text-sm font-semibold">Selected PDFs outside the ready list</legend>
          <p class="my-1 text-sm text-slate-700">
            {loading() || nextPage()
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
        <For each={ready()} keyed={(document) => document.document_id}>
          {(document) => <Choice document={document()} />}
        </For>
        <Show when={loading()}><p role="status" class="my-2 text-sm text-slate-700">Loading ready PDFs…</p></Show>
        <Show when={!loading() && !failed() && ready().length === 0}>
          <p class="my-2 text-sm text-slate-700">{nextCursor() ? 'No ready PDFs on this page.' : 'No ready PDFs found.'}</p>
        </Show>
        <Show when={failed()}>
          <p role="alert" class="mt-2 text-sm text-red-700">Could not load ready PDFs.</p>
        </Show>
        <Show when={nextPage()}>
          {(page) => (
            <button type="button" class={`${buttonClass} my-2 aria-disabled:opacity-50`} aria-disabled={loading() ? 'true' : undefined}
              onClick={(event) => void loadPage(page().cursor, event.currentTarget)}>
              {failed() ? 'Retry loading PDFs' : 'Load more PDFs'}
            </button>
          )}
        </Show>
      </fieldset>
      <div class="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-slate-200 pt-3">
        <p role="status" class="mr-auto text-sm text-slate-700">{selected().length} of {maxSelectedPdfs} selected</p>
        <button ref={cancelButton} type="button" class={buttonClass} onClick={() => close()}>Cancel</button>
        <button type="button" class={buttonClass} disabled={!selected().length || !!unlisted().length} onClick={apply}>Use selected PDFs</button>
      </div>
    </dialog>
  );
}
