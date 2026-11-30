import { useNavigate } from '@solidjs/router';
import { createEffect, createSignal, Show } from 'solid-js';

import { paths } from '../../router';
import { useChat } from '../chat/chat-context';
import { askModeHref } from '../chat/chat-navigation';
import { getExtractionUrl } from './api';
import type { DocumentStatus } from './api';
import DocumentCollection from './DocumentCollection';
import { actionClass, dialogClass, primaryActionClass, quietActionClass, ReadinessBadge, RecoveryActions } from './DocumentControls';
import { DOCUMENT_STATUS_ERROR, DOCUMENT_UNAVAILABLE, useDocumentWorkspace } from './document-workspace';
import { completedDocument, extractionDescription, getIndexFeedback, readinessTone } from './search-readiness';

export default function DocumentUpload() {
  const workspace = useDocumentWorkspace();
  const chat = useChat();
  const navigate = useNavigate();
  const detail = () => {
    const id = workspace.selectedId();
    return id ? workspace.details().get(id) : undefined;
  };
  const currentDocument = () => detail()?.statusError === DOCUMENT_UNAVAILABLE ? undefined : detail()?.status;
  const [confirmation, setConfirmation] = createSignal<DocumentStatus>();
  let statusView: HTMLElement | undefined;
  let deleteTrigger: HTMLButtonElement | undefined;
  let deleteDialog: HTMLDialogElement | undefined;
  let cancelButton: HTMLButtonElement | undefined;
  let focusDetails = false;
  let returnToRow: string | undefined;

  function closeConfirmation() {
    if (deleteDialog?.open) deleteDialog.close();
    setConfirmation(undefined);
  }

  createEffect(workspace.selectedId, (id) => {
    closeConfirmation();
    if (id && focusDetails) {
      focusDetails = false;
      statusView?.focus();
    }
    if (!id && returnToRow) {
      window.document.querySelector<HTMLElement>(`[data-document-id="${returnToRow}"]`)?.focus();
      returnToRow = undefined;
    }
  });

  function onSelect(event: MouseEvent) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (event.currentTarget instanceof HTMLElement && event.currentTarget.dataset.documentId === workspace.selectedId()) {
      statusView?.focus();
    } else {
      focusDetails = true;
    }
  }

  function cancelConfirmation() {
    closeConfirmation();
    deleteTrigger?.focus();
  }

  function askDocument(document: DocumentStatus) {
    chat.newChat('pdfs');
    chat.setScope({ kind: 'selected', documents: [{ document_id: document.document_id, filename: document.filename }] });
    void navigate(askModeHref('pdfs'));
  }

  return (
    <div class="mx-auto grid max-w-[78rem] min-w-0 items-start gap-5 md:grid-cols-[minmax(0,1fr)_minmax(15rem,33%)] lg:gap-8">
      <div class={workspace.selectedId() ? 'hidden min-w-0 md:block' : 'min-w-0'}>
        <div class="mb-4 flex min-h-11 flex-wrap items-center justify-between gap-3 sm:mb-6">
          <h1 class="text-3xl font-semibold tracking-tight sm:text-4xl">Documents</h1>
          <button type="button" class={primaryActionClass} aria-haspopup="dialog" onClick={() => workspace.openUpload()}>
            <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 16V4m-4 4 4-4 4 4M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" />
            </svg>
            Upload PDF
          </button>
        </div>
        <DocumentCollection onSelect={onSelect} />
      </div>

      <aside class={['min-w-0 space-y-3 rounded-2xl border border-line bg-panel p-4 md:block lg:p-6', { hidden: !workspace.selectedId() }]}
        aria-label="Document details" tabindex={-1} ref={statusView}>
        <Show when={workspace.selectedId()}>
          <a href={paths()} noscroll="" class={`${quietActionClass} -ml-2.5 md:hidden`}
            onClick={() => { returnToRow = workspace.selectedId(); }}>
            <span aria-hidden="true">←</span> Documents
          </a>
        </Show>
        <p class="text-sm font-semibold text-muted">Document details</p>
        <Show when={!workspace.selectedId()}><p class="text-sm text-muted">Select a PDF to see its details.</p></Show>
        <div class="space-y-3" aria-live="polite">
          <Show when={currentDocument()}>
            {(current) => (
              <section class="space-y-3" aria-label="Processing status">
                <h2 class="text-xl font-semibold tracking-tight wrap-anywhere">{current().filename || 'Uploaded PDF'}</h2>
                <ReadinessBadge document={current()} />
                <Show when={detail()?.statusError}>
                  <p class="text-sm text-danger">Last known readiness is stale.</p>
                </Show>
                <ProcessingStages document={current()} />
                <p class="text-sm text-muted">{extractionDescription(current())}</p>
                <Show when={current().status === 'failed'}>
                  <p class="text-sm text-muted">{current().attempts} {current().attempts === 1 ? 'attempt' : 'attempts'}</p>
                </Show>
                <Show when={completedDocument(current())}>
                  {(complete) => (
                    <>
                      <Show when={getIndexFeedback(complete().index).description}>
                        {(description) => <p class="text-sm text-muted">{description()}</p>}
                      </Show>
                      <Show when={complete().index?.status === 'ready'}>
                        <button type="button" class={primaryActionClass} disabled={Boolean(detail()?.statusError) || detail()?.checking || chat.loading()}
                          onClick={() => askDocument(complete())}>Ask about this PDF</button>
                      </Show>
                      <div class="flex flex-wrap gap-x-4 gap-y-2 text-sm font-semibold text-accent">
                        <a class="underline underline-offset-2" href={paths.documents(complete().document_id).pages(1)}>Open PDF preview</a>
                        <a class="underline underline-offset-2" href={getExtractionUrl(complete().document_id)} rel="external">Open extraction JSON</a>
                      </div>
                      <Show when={!complete().index}>
                        <details class="text-sm text-muted">
                          <summary>Operator recovery</summary>
                          <p class="mt-2">Confirm the missing job from the backend directory with the index status command.</p>
                          <code class="mt-1 block wrap-anywhere">
                            uv run --locked --env-file ../.env python -m document_index status {complete().document_id}
                          </code>
                          <p class="mt-2">Confirm the workers are running before uploading the replacement.</p>
                        </details>
                      </Show>
                    </>
                  )}
                </Show>
                <RecoveryActions document={current()} />
                <Show when={readinessTone(current()) !== 'ready' || detail()?.statusError}>
                  <button type="button" class={actionClass} aria-haspopup="dialog" onClick={() => workspace.openActivity(current().document_id)}>
                    Investigate in Activity
                  </button>
                </Show>
                <div class="border-t border-line pt-2">
                  <button type="button" ref={deleteTrigger}
                    class={`${quietActionClass} -ml-2.5 text-danger hover:bg-danger-soft`}
                    disabled={workspace.deletionFeedback() === 'submitting'}
                    onClick={() => {
                      setConfirmation(current());
                      deleteDialog?.showModal();
                      cancelButton?.focus();
                    }}>
                    {workspace.deletionFeedback() === 'submitting' ? 'Deleting document…'
                      : workspace.deletionFeedback() === 'failed' ? 'Retry deletion' : 'Delete document'}
                  </button>
                  <Show when={workspace.deletionFeedback() === 'failed'}>
                    <p role="alert" class="mt-2 text-sm text-danger">Could not delete the document. Try again.</p>
                  </Show>
                </div>
              </section>
            )}
          </Show>
          <Show when={detail()?.statusError}>
            <p class="text-sm text-danger">{detail()?.statusError}</p>
            <Show when={detail()?.statusError === DOCUMENT_STATUS_ERROR && workspace.selectedId()}>
              {(id) => <button type="button" class={actionClass} onClick={() => workspace.checkStatus(id())}>Retry document readiness</button>}
            </Show>
          </Show>
          <Show when={workspace.selectedId() && !currentDocument() && !detail()?.statusError && !workspace.deletionFeedback()}>
            <p class="text-sm text-muted">Checking processing status…</p>
          </Show>
          <Show when={workspace.deletionFeedback() === 'pending' || workspace.deletionFeedback() === 'status-error'}>
            <p class="text-sm font-semibold">Document deleted.</p>
            <p class="text-sm text-muted">Original PDF cleanup is pending.</p>
          </Show>
          <Show when={workspace.deletionFeedback() === 'status-error'}>
            <p class="text-sm text-danger">Could not check original PDF cleanup.</p>
            <button type="button" class={actionClass}
              onClick={() => {
                const id = workspace.selectedId();
                if (id) workspace.retryCleanupStatus(id);
              }}>Retry cleanup status</button>
          </Show>
          <Show when={workspace.deletionFeedback() === 'completed'}>
            <p class="text-sm text-muted">Document deleted and original PDF removed.</p>
          </Show>
        </div>
      </aside>

      <dialog ref={deleteDialog} aria-labelledby="delete-document-heading" aria-describedby="delete-document-description"
        class={dialogClass} onCancel={(event) => { event.preventDefault(); cancelConfirmation(); }}>
        <h2 id="delete-document-heading" class="text-xl font-semibold">Delete document?</h2>
        <p id="delete-document-description" class="mt-3 text-sm wrap-anywhere text-muted">
          Permanently remove <strong>{confirmation()?.filename || 'Uploaded PDF'}</strong>, its
          extracted data, and its original PDF? This cannot be undone.
        </p>
        <div class="mt-5 flex flex-wrap justify-end gap-2">
          <button type="button" ref={cancelButton} class={actionClass} onClick={cancelConfirmation}>Cancel</button>
          <button type="button" class={`${actionClass} text-danger hover:bg-danger-soft`}
            onClick={() => {
              const target = confirmation();
              if (!target) return;
              closeConfirmation();
              statusView?.focus();
              void workspace.submitDeletion(target.document_id);
            }}>
            Delete permanently
          </button>
        </div>
      </dialog>
    </div>
  );
}

function ProcessingStages(props: { document: DocumentStatus }) {
  const extraction = () => {
    switch (props.document.status) {
      case 'completed': return 'Complete';
      case 'failed': return 'Failed';
      case 'pending': return 'Queued';
      case 'processing': return 'In progress';
    }
  };
  const indexing = () => {
    const document = props.document;
    if (document.status !== 'completed') return 'Waiting';
    switch (document.index?.status) {
      case 'ready': return 'Complete';
      case 'failed': return 'Failed';
      case 'pending': return 'Queued';
      case 'processing': return 'In progress';
      case 'no_text': return 'No text';
      default: return 'Unavailable';
    }
  };

  return (
    <ol aria-label="Processing stages" class="divide-y divide-line rounded-xl border border-line bg-canvas px-3 text-sm">
      <ProcessingStage label="Upload confirmed" status="Complete" />
      <ProcessingStage label="Text extraction" status={extraction()} />
      <ProcessingStage label="Search preparation" status={indexing()} />
    </ol>
  );
}

function ProcessingStage(props: { label: string; status: string }) {
  return (
    <li class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 py-2">
      <span class="font-medium">{props.label}</span>
      <span class={props.status === 'Complete' ? 'text-xs text-success' : props.status === 'Failed' ? 'text-xs text-danger' : 'text-xs text-muted'}>
        {props.status}
      </span>
    </li>
  );
}
