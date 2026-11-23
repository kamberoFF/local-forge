import { useSearchParams } from '@solidjs/router';
import { createEffect, createSignal, onSettled, Show } from 'solid-js';

import {
  deleteDocument,
  DocumentApiError,
  getDeletionStatus,
  getExtractionUrl,
  getStatus,
  isDocumentId,
  listDocuments,
  replayDocument,
  uploadPdf,
} from './api';
import type { DeletionStatus, DocumentPage, DocumentStatus, DocumentSummary } from './api';
import DocumentCollection, { statusLabels } from './DocumentCollection';

const POLL_INTERVAL_MS = 1500;
const DOCUMENT_UNAVAILABLE = 'This document is unavailable.';

const failureMessages: ReadonlyMap<string, string> = new Map([
  ['empty', 'The PDF is empty.'],
  ['non_pdf', 'The uploaded file must be a PDF.'],
  [
    'invalid',
    'The PDF is malformed or unreadable. Export a fresh copy and upload it again.',
  ],
  ['password_required', 'The PDF requires a password.'],
  ['upload_too_large', 'The PDF exceeds the upload size limit.'],
  [
    'too_many_pages',
    'The PDF exceeds the page limit. Split it and upload a smaller PDF.',
  ],
  [
    'output_too_large',
    'The extracted text exceeds the size limit. Upload a smaller PDF.',
  ],
  [
    'processing_interrupted',
    'Processing was interrupted repeatedly.',
  ],
  ['processing_unavailable', 'An original or a processing service was unavailable.'],
]);

type FailedDocument = Extract<DocumentStatus, { status: 'failed' }>;
type StatusMonitor = {
  controller: AbortController;
  followUntilFinished: boolean;
  timer?: ReturnType<typeof setTimeout>;
};
type CleanupMonitor = Pick<StatusMonitor, 'controller' | 'timer'>;
type DeletionFeedback = DeletionStatus | 'submitting' | 'failed' | 'status-error';
type CollectionRequest = {
  controller: AbortController;
  updates: Map<string, DocumentSummary>;
};

export default function DocumentUpload() {
  const [search, setSearch] = useSearchParams();
  const selectedId = () => {
    const id = search.document;
    return typeof id === 'string' && isDocumentId(id) ? id.toLowerCase() : undefined;
  };
  const [document, setDocument] = createSignal<DocumentStatus>();
  const [uploading, setUploading] = createSignal(false);
  const [uploadError, setUploadError] = createSignal('');
  const [statusError, setStatusError] = createSignal('');
  const [replaying, setReplaying] = createSignal(false);
  const [replayError, setReplayError] = createSignal(false);
  const [page, setPage] = createSignal<DocumentPage>({ items: [], next_cursor: null });
  const [loadingCollection, setLoadingCollection] = createSignal(true);
  const [collectionError, setCollectionError] = createSignal(false);
  const [confirmation, setConfirmation] = createSignal<DocumentStatus>();
  const [deletionFeedback, setDeletionFeedback] = createSignal<DeletionFeedback>();
  let upload: AbortController | undefined;
  let currentSelection: string | undefined;
  const monitors = new Map<string, StatusMonitor>();
  const deletions = new Map<string, AbortController>();
  const acceptedDeletions = new Map<string, DeletionStatus>();
  let cleanupMonitor: CleanupMonitor | undefined;
  let replay: AbortController | undefined;
  let collectionRequest: CollectionRequest | undefined;
  let statusView: HTMLDivElement | undefined;
  let deleteTrigger: HTMLButtonElement | undefined;
  let deleteDialog: HTMLDialogElement | undefined;
  let cancelButton: HTMLButtonElement | undefined;

  async function loadPage(cursor: string | null) {
    if (collectionRequest) return;
    const request: CollectionRequest = {
      controller: new AbortController(),
      updates: new Map(),
    };
    collectionRequest = request;
    const { signal } = request.controller;
    setLoadingCollection(true);
    setCollectionError(false);
    try {
      const next = await listDocuments(cursor, signal);
      if (signal.aborted) return;
      setPage((previous) => {
        const items = next.items
          .filter((item) => !acceptedDeletions.has(item.document_id))
          .map((item) => request.updates.get(item.document_id) ?? item);
        return {
          items: cursor === null ? items : [...previous.items, ...items],
          next_cursor: next.next_cursor,
        };
      });
    } catch {
      if (!signal.aborted) setCollectionError(true);
    } finally {
      if (!signal.aborted) {
        collectionRequest = undefined;
        setLoadingCollection(false);
      }
    }
  }

  function reloadCollection() {
    collectionRequest?.controller.abort();
    collectionRequest = undefined;
    setPage({ items: [], next_cursor: null });
    void loadPage(null);
  }

  function updateListedDocument(summary: DocumentSummary) {
    collectionRequest?.updates.set(summary.document_id, summary);
    setPage((previous) => ({
      ...previous,
      items: previous.items.map((item) =>
        item.document_id === summary.document_id ? summary : item,
      ),
    }));
  }

  function stopMonitoring(id: string) {
    const monitor = monitors.get(id);
    if (monitor) {
      monitor.controller.abort();
      clearTimeout(monitor.timer);
      monitors.delete(id);
    }
  }

  async function poll(id: string, monitor: StatusMonitor) {
    const { signal } = monitor.controller;
    try {
      const next = await getStatus(id, signal);
      if (signal.aborted) return;
      if (currentSelection === id) {
        setDocument(next);
        setStatusError('');
      }
      updateListedDocument(next);
      if (next.status === 'completed' || next.status === 'failed') {
        stopMonitoring(id);
        return;
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof DocumentApiError && error.status === 404) {
        if (currentSelection === id) setStatusError(DOCUMENT_UNAVAILABLE);
        stopMonitoring(id);
        return;
      }
      if (currentSelection === id) {
        setStatusError('Could not check processing status. Retrying…');
      }
    }
    monitor.timer = setTimeout(() => void poll(id, monitor), POLL_INTERVAL_MS);
  }

  function startMonitoring(id: string, followUntilFinished = false) {
    const monitor: StatusMonitor = {
      controller: new AbortController(),
      followUntilFinished:
        followUntilFinished || (monitors.get(id)?.followUntilFinished ?? false),
    };
    stopMonitoring(id);
    monitors.set(id, monitor);
    void poll(id, monitor);
  }

  function closeConfirmation() {
    if (deleteDialog?.open) deleteDialog.close();
    setConfirmation(undefined);
  }

  function cancelConfirmation() {
    closeConfirmation();
    deleteTrigger?.focus();
  }

  function confirmDeletion(target: DocumentStatus) {
    if (target.document_id !== currentSelection || deletions.has(target.document_id)) return;
    setConfirmation(target);
    deleteDialog?.showModal();
    cancelButton?.focus();
  }

  function stopCleanupMonitoring() {
    cleanupMonitor?.controller.abort();
    clearTimeout(cleanupMonitor?.timer);
    cleanupMonitor = undefined;
  }

  async function pollCleanup(id: string, monitor: CleanupMonitor) {
    const { signal } = monitor.controller;
    try {
      const status = await getDeletionStatus(id, signal);
      if (signal.aborted) return;
      setDeletionFeedback(status);
      if (status === 'completed') {
        acceptedDeletions.set(id, status);
        stopCleanupMonitoring();
        return;
      }
    } catch {
      if (signal.aborted) return;
      setDeletionFeedback('status-error');
    }
    monitor.timer = setTimeout(() => void pollCleanup(id, monitor), POLL_INTERVAL_MS);
  }

  function showAcceptedDeletion(id: string, status: DeletionStatus) {
    setDocument(undefined);
    setStatusError(DOCUMENT_UNAVAILABLE);
    setDeletionFeedback(status);
    if (status === 'pending') {
      const monitor = { controller: new AbortController() };
      cleanupMonitor = monitor;
      void pollCleanup(id, monitor);
    }
  }

  async function submitDeletion() {
    const target = confirmation();
    if (!target) return;
    const id = target.document_id;
    if (id !== currentSelection || deletions.has(id)) return;
    const controller = new AbortController();
    const { signal } = controller;
    deletions.set(id, controller);
    closeConfirmation();
    statusView?.focus();
    setDeletionFeedback('submitting');
    try {
      const status = await deleteDocument(id, signal);
      if (signal.aborted) return;
      acceptedDeletions.set(id, status);
      stopMonitoring(id);
      setPage((previous) => ({
        ...previous,
        items: previous.items.filter((item) => item.document_id !== id),
      }));
      if (currentSelection !== id) return;
      replay?.abort();
      replay = undefined;
      setReplaying(false);
      showAcceptedDeletion(id, status);
    } catch {
      if (!signal.aborted && currentSelection === id) {
        setDeletionFeedback('failed');
      }
    } finally {
      deletions.delete(id);
    }
  }

  function selectDocument(id?: string, accepted?: DocumentStatus) {
    if (
      currentSelection &&
      currentSelection !== id &&
      !monitors.get(currentSelection)?.followUntilFinished
    ) {
      stopMonitoring(currentSelection);
    }
    currentSelection = id;
    closeConfirmation();
    stopCleanupMonitoring();
    replay?.abort();
    replay = undefined;
    setReplaying(false);
    setReplayError(false);
    const deletionStatus = id ? acceptedDeletions.get(id) : undefined;
    if (id && deletionStatus) {
      showAcceptedDeletion(id, deletionStatus);
      return;
    }
    setDeletionFeedback(id && deletions.has(id) ? 'submitting' : undefined);
    setStatusError('');
    setDocument(accepted);
    if (id) startMonitoring(id, accepted !== undefined);
  }

  createEffect(selectedId, (id) => {
    if (id !== currentSelection) selectDocument(id);
  });

  function focusSelection(event: MouseEvent) {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) return;
    statusView?.focus();
  }

  onSettled(() => {
    reloadCollection();
    return () => {
      upload?.abort();
      replay?.abort();
      collectionRequest?.controller.abort();
      stopCleanupMonitoring();
      for (const request of deletions.values()) request.abort();
      for (const id of monitors.keys()) stopMonitoring(id);
    };
  });

  async function submit(
    event: SubmitEvent & { currentTarget: HTMLFormElement },
  ) {
    event.preventDefault();
    if (upload) return;
    const form = event.currentTarget;
    const input = form.elements.namedItem('file');
    const file =
      input instanceof HTMLInputElement ? input.files?.[0] : undefined;
    if (!file) return;

    upload = new AbortController();
    const { signal } = upload;
    setUploading(true);
    setUploadError('');
    try {
      const accepted = await uploadPdf(file, signal);
      if (signal.aborted) return;
      setSearch({ document: accepted.document_id }, { replace: true });
      form.reset();
      selectDocument(accepted.document_id, accepted);
      reloadCollection();
    } catch (error) {
      if (!signal.aborted) {
        setUploadError(
          error instanceof DocumentApiError
            ? error.message
            : 'The upload could not be confirmed. Check your connection and try again.',
        );
      }
    } finally {
      upload = undefined;
      if (!signal.aborted) setUploading(false);
    }
  }

  async function replayFailure(failure: FailedDocument) {
    if (replay || !failure.failure_notification_confirmed) return;
    const request = new AbortController();
    replay = request;
    setReplaying(true);
    setReplayError(false);
    try {
      const accepted = await replayDocument(failure, request.signal);
      if (request.signal.aborted) return;
      setDocument(accepted);
      updateListedDocument(accepted);
      startMonitoring(failure.document_id, true);
    } catch (error) {
      if (request.signal.aborted) return;
      if (error instanceof DocumentApiError && error.status === 409) {
        setDocument(undefined);
        startMonitoring(failure.document_id);
      } else {
        setReplayError(true);
      }
    } finally {
      if (!request.signal.aborted) {
        replay = undefined;
        setReplaying(false);
      }
    }
  }

  return (
    <>
      <form
        class="mt-8 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm sm:p-8"
        aria-labelledby="upload-heading"
        onSubmit={submit}
      >
        <h2 id="upload-heading" class="text-xl font-semibold">
          Upload a PDF
        </h2>
        <label for="pdf-file" class="mt-5 block text-sm font-medium">
          PDF file
        </label>
        <input
          id="pdf-file"
          name="file"
          class="mt-2 block w-full rounded-lg border border-slate-300 p-2 text-sm file:mr-3 file:rounded-md file:border-0 file:bg-slate-100 file:px-3 file:py-2 file:font-semibold file:text-slate-800"
          type="file"
          accept=".pdf,application/pdf"
          required
        />
        <button
          class="mt-5 rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-700 disabled:opacity-50"
          type="submit"
          disabled={uploading()}
        >
          {uploading() ? 'Uploading…' : 'Upload PDF'}
        </button>
        <Show when={uploadError()}>
          <p role="alert" class="mt-4 text-sm text-red-700">
            {uploadError()}
          </p>
        </Show>
      </form>

      <div aria-live="polite" tabindex={-1} ref={statusView}>
        <Show when={document()}>
          {(current) => (
            <section
              class="mt-5 rounded-2xl border border-slate-200 bg-white p-6 sm:p-8"
              aria-label="Processing status"
            >
              <p class="text-sm font-semibold text-slate-600">
                {statusLabels[current().status]}
              </p>
              <h2 class="mt-1 break-words text-lg font-semibold">
                {current().filename || 'Uploaded PDF'}
              </h2>
              <DocumentOutcome
                document={current()}
                replaying={replaying()}
                replayError={replayError()}
                onReplay={replayFailure}
                onCheckStatus={startMonitoring}
              />
              <button
                class="mt-4 block rounded-lg border border-red-200 px-3 py-2 text-sm font-semibold text-red-800 hover:bg-red-50 disabled:opacity-50"
                type="button"
                ref={deleteTrigger}
                disabled={deletionFeedback() === 'submitting'}
                onClick={() => confirmDeletion(current())}
              >
                {deletionFeedback() === 'submitting' ? 'Deleting document…' :
                  deletionFeedback() === 'failed' ? 'Retry deletion' : 'Delete document'}
              </button>
              <Show when={deletionFeedback() === 'failed'}>
                <p role="alert" class="mt-2 text-sm text-red-700">
                  Could not delete the document. Try again.
                </p>
              </Show>
            </section>
          )}
        </Show>
        <Show when={statusError()}>
          <p class="mt-4 text-sm text-red-700">{statusError()}</p>
        </Show>
        <Show when={selectedId() && !document() && !statusError() && !deletionFeedback()}>
          <p class="mt-4 text-sm text-slate-700">Checking processing status…</p>
        </Show>
        <Show when={deletionFeedback() === 'pending' || deletionFeedback() === 'status-error'}>
          <p class="mt-4 text-sm text-slate-700">Original PDF cleanup is pending.</p>
        </Show>
        <Show when={deletionFeedback() === 'status-error'}>
          <p class="mt-2 text-sm text-red-700">Could not check original PDF cleanup. Retrying…</p>
        </Show>
        <Show when={deletionFeedback() === 'completed'}>
          <p class="mt-4 text-sm text-slate-700">Document deleted and original PDF removed.</p>
        </Show>
      </div>
      <DocumentCollection
        page={page()}
        loading={loadingCollection()}
        loadError={collectionError()}
        onLoadMore={() => void loadPage(page().next_cursor)}
        onSelect={focusSelection}
      />
      <dialog
        ref={deleteDialog}
        aria-labelledby="delete-document-heading"
        aria-describedby="delete-document-description"
        class="m-auto w-[calc(100%-2rem)] max-w-md rounded-2xl border border-slate-200 bg-white p-6 text-slate-900 shadow-xl backdrop:bg-slate-950/50"
        onCancel={(event) => {
          event.preventDefault();
          cancelConfirmation();
        }}
      >
        <h2 id="delete-document-heading" class="text-lg font-semibold">Delete document?</h2>
        <p id="delete-document-description" class="mt-3 break-words text-sm text-slate-700">
          Permanently remove <strong>{confirmation()?.filename || 'Uploaded PDF'}</strong>, its
          extracted data, and its original PDF? This cannot be undone.
        </p>
        <div class="mt-6 flex flex-wrap justify-end gap-3">
          <button
            type="button"
            ref={cancelButton}
            class="rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold hover:bg-slate-50"
            onClick={cancelConfirmation}
          >
            Cancel
          </button>
          <button
            type="button"
            class="rounded-lg bg-red-700 px-3 py-2 text-sm font-semibold text-white hover:bg-red-800"
            onClick={() => void submitDeletion()}
          >
            Delete permanently
          </button>
        </div>
      </dialog>
    </>
  );
}

function DocumentOutcome(props: {
  document: DocumentStatus;
  replaying: boolean;
  replayError: boolean;
  onReplay: (document: FailedDocument) => void;
  onCheckStatus: (id: string) => void;
}) {
  const failure = () => {
    const current = props.document;
    return current.status === 'failed' ? current : undefined;
  };

  function description() {
    const document = props.document;
    switch (document.status) {
      case 'pending':
        return document.attempts
          ? 'Waiting to retry.'
          : 'Waiting for a worker.';
      case 'processing':
        return 'Extracting text and page references.';
      case 'completed':
        return `${document.page_count} ${document.page_count === 1 ? 'page' : 'pages'} extracted`;
      case 'failed':
        return failureMessages.get(document.error_code) ?? 'Processing failed.';
    }
  }

  return (
    <>
      <p class="mt-2 text-sm text-slate-700">{description()}</p>
      <Show when={props.document.status === 'completed'}>
        <a
          class="mt-4 inline-block text-sm font-semibold text-sky-800 underline"
          href={getExtractionUrl(props.document.document_id)}
          rel="external"
        >
          Open extraction JSON
        </a>
      </Show>
      <Show when={failure()}>
        {(failed) => (
          <div class="mt-3 text-sm text-slate-700">
            <p>{failed().attempts} {failed().attempts === 1 ? 'attempt' : 'attempts'}</p>
            <Show when={failed().error_code === 'invalid' || failed().error_code === 'password_required'}>
              <p class="mt-2">Replaying this PDF will likely fail again.</p>
            </Show>
            <Show
              when={failed().failure_notification_confirmed}
              fallback={
                <>
                  <p class="mt-2">Waiting for the failure notification to be confirmed.</p>
                  <button
                    class="mt-3 font-semibold text-sky-800 underline"
                    type="button"
                    onClick={() => props.onCheckStatus(failed().document_id)}
                  >
                    Check status again
                  </button>
                </>
              }
            >
              <button
                class="mt-3 rounded-lg bg-slate-900 px-4 py-2 font-semibold text-white hover:bg-slate-700 disabled:opacity-50"
                type="button"
                disabled={props.replaying}
                onClick={() => props.onReplay(failed())}
              >
                {props.replaying ? 'Submitting replay…' : 'Replay extraction'}
              </button>
            </Show>
            <Show when={props.replayError}>
              <p role="alert" class="mt-2 text-red-700">
                Could not replay extraction. Try again.
              </p>
            </Show>
          </div>
        )}
      </Show>
    </>
  );
}
