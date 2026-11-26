import { useSearchParams } from '@solidjs/router';
import { createEffect, createMemo, createSignal, onSettled, Show } from 'solid-js';

import { paths } from '../../router';
import {
  deleteDocument,
  DocumentApiError,
  getDeletionStatus,
  getExtractionUrl,
  getStatus,
  isDocumentId,
  listDocuments,
  replayDocument,
  retryIndex,
} from './api';
import type {
  DeletionStatus, DocumentPage, DocumentStatus, DocumentSummary, IndexRetryRequest,
} from './api';
import DocumentCollection from './DocumentCollection';
import { getIndexFeedback, isPreparing, readinessLabel } from './search-readiness';
import { formatUploadSize, useUploads } from './upload-context';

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
type Recovery =
  | { kind: 'extraction'; failure: FailedDocument }
  | { kind: 'indexing'; failure: IndexRetryRequest };
type StatusMonitor = {
  controller: AbortController;
  followUntilFinished: boolean;
  timer?: ReturnType<typeof setTimeout>;
};
type CleanupMonitor = Pick<StatusMonitor, 'controller' | 'timer'>;
type DeletionFeedback = DeletionStatus | 'submitting' | 'failed' | 'status-error';
type CollectionRequest = {
  controller: AbortController;
  updates: Map<string, DocumentSummary | null>;
  refreshing: boolean;
};

export default function DocumentUpload() {
  const uploads = useUploads();
  const [search] = useSearchParams();
  const selectedId = () => {
    const id = search.document;
    return typeof id === 'string' && isDocumentId(id) ? id.toLowerCase() : undefined;
  };
  const transferring = () => {
    const kind = uploads.phase().kind;
    return kind === 'sending' || kind === 'confirming';
  };
  const [document, setDocument] = createSignal<DocumentStatus>();
  const [statusError, setStatusError] = createSignal('');
  const [replaying, setReplaying] = createSignal(false);
  const [replayError, setReplayError] = createSignal(false);
  const [page, setPage] = createSignal<DocumentPage>({ items: [], next_cursor: null });
  const [loadingCollection, setLoadingCollection] = createSignal(true);
  const [collectionError, setCollectionError] = createSignal(false);
  const [collectionRefreshError, setCollectionRefreshError] = createSignal(false);
  const [confirmation, setConfirmation] = createSignal<DocumentStatus>();
  const [deletionFeedback, setDeletionFeedback] = createSignal<DeletionFeedback>();
  let currentSelection: string | undefined;
  const monitors = new Map<string, StatusMonitor>();
  const deletions = new Map<string, AbortController>();
  const acceptedDeletions = new Map<string, DeletionStatus>();
  let cleanupMonitor: CleanupMonitor | undefined;
  let replay: AbortController | undefined;
  let collectionRequest: CollectionRequest | undefined;
  let loadedPages = 0;
  let statusView: HTMLDivElement | undefined;
  let deleteTrigger: HTMLButtonElement | undefined;
  let deleteDialog: HTMLDialogElement | undefined;
  let cancelButton: HTMLButtonElement | undefined;

  async function loadPage(cursor: string | null, refreshPages = 0) {
    const refreshing = refreshPages > 0;
    if (collectionRequest) {
      if (refreshing || !collectionRequest.refreshing) return;
      collectionRequest.controller.abort();
    }
    const request: CollectionRequest = {
      controller: new AbortController(),
      updates: new Map(),
      refreshing,
    };
    collectionRequest = request;
    const { signal } = request.controller;
    if (!refreshing) {
      setLoadingCollection(true);
      setCollectionError(false);
    }
    try {
      let next = await listDocuments(cursor, signal);
      const fetchedItems = [...next.items];
      let fetchedPages = 1;
      while (fetchedPages < refreshPages && next.next_cursor !== null && !signal.aborted) {
        next = await listDocuments(next.next_cursor, signal);
        fetchedItems.push(...next.items);
        fetchedPages++;
      }
      if (signal.aborted) return;
      loadedPages = cursor === null ? fetchedPages : loadedPages + 1;
      setCollectionRefreshError(false);
      setPage((previous) => {
        const items = fetchedItems
          .filter((item) => !acceptedDeletions.has(item.document_id))
          .map((item) => request.updates.has(item.document_id) ? request.updates.get(item.document_id) : item)
          .filter((item) => item != null);
        const previousIds = new Set(previous.items.map((item) => item.document_id));
        return {
          items: cursor === null ? items : [...previous.items, ...items.filter(
            (item) => !previousIds.has(item.document_id),
          )],
          next_cursor: next.next_cursor,
        };
      });
    } catch {
      if (!signal.aborted) {
        if (refreshing) setCollectionRefreshError(true);
        else setCollectionError(true);
      }
    } finally {
      if (!signal.aborted) {
        collectionRequest = undefined;
        if (!refreshing) setLoadingCollection(false);
      }
    }
  }

  function reloadCollection() {
    collectionRequest?.controller.abort();
    collectionRequest = undefined;
    loadedPages = 0;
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
      if (!isPreparing(next)) {
        stopMonitoring(id);
        return;
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof DocumentApiError && error.status === 404) {
        if (currentSelection === id) {
          setDocument(undefined);
          setStatusError(DOCUMENT_UNAVAILABLE);
        }
        collectionRequest?.updates.set(id, null);
        setPage((previous) => ({
          ...previous,
          items: previous.items.filter((item) => item.document_id !== id),
        }));
        stopMonitoring(id);
        return;
      }
      if (currentSelection === id) {
        setStatusError('Could not check document readiness.');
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
      stopCleanupMonitoring();
      return;
    }
    monitor.timer = setTimeout(() => void pollCleanup(id, monitor), POLL_INTERVAL_MS);
  }

  function showAcceptedDeletion(id: string, status: DeletionStatus) {
    setDocument(undefined);
    setStatusError('');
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
      const upload = uploads.phase();
      if (upload.kind === 'accepted' && upload.documentId === id) uploads.dismiss();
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

  function selectDocument(id?: string) {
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
    setDocument(undefined);
    if (id) startMonitoring(id);
  }

  createEffect(selectedId, (id) => {
    if (id !== currentSelection) selectDocument(id);
  });

  const hasUnselectedPreparingRows = createMemo(
    () => page().items.some((item) => item.document_id !== selectedId() && isPreparing(item)),
  );
  createEffect(
    hasUnselectedPreparingRows,
    (hasPreparingRows) => {
      if (!hasPreparingRows) {
        setCollectionRefreshError(false);
        return;
      }
      let timer: ReturnType<typeof setTimeout>;
      let stopped = false;
      function scheduleRefresh() {
        timer = setTimeout(async () => {
          await loadPage(null, loadedPages);
          if (!stopped) scheduleRefresh();
        }, POLL_INTERVAL_MS);
      }
      scheduleRefresh();
      return () => {
        stopped = true;
        clearTimeout(timer);
      };
    },
  );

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
    uploads.ensureLimits();
    reloadCollection();
    return () => {
      replay?.abort();
      collectionRequest?.controller.abort();
      stopCleanupMonitoring();
      for (const request of deletions.values()) request.abort();
      for (const id of monitors.keys()) stopMonitoring(id);
    };
  });

  createEffect(
    () => {
      const current = uploads.phase();
      return current.kind === 'accepted' ? current.documentId : undefined;
    },
    (acceptedId) => {
      if (acceptedId !== undefined) reloadCollection();
    },
  );

  function submit(
    event: SubmitEvent & { currentTarget: HTMLFormElement },
  ) {
    event.preventDefault();
    if (uploads.busy()) return;
    const form = event.currentTarget;
    const input = form.elements.namedItem('file');
    const file =
      input instanceof HTMLInputElement ? input.files?.[0] : undefined;
    if (!file) return;
    if (uploads.start(file)) form.reset();
  }

  async function recover(recovery: Recovery) {
    if (replay) return;
    const { failure } = recovery;
    const request = new AbortController();
    replay = request;
    setReplaying(true);
    setReplayError(false);
    try {
      const accepted = recovery.kind === 'extraction'
        ? await replayDocument(recovery.failure, request.signal)
        : await retryIndex(recovery.failure, request.signal);
      if (request.signal.aborted) return;
      setDocument(accepted);
      updateListedDocument(accepted);
      startMonitoring(failure.document_id, true);
    } catch (error) {
      if (request.signal.aborted) return;
      if (error instanceof DocumentApiError && (error.status === 409 || error.status === 404)) {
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
      <DocumentCollection
        page={page()}
        loading={loadingCollection()}
        loadError={collectionError()}
        refreshError={collectionRefreshError()}
        staleDocumentId={statusError() && statusError() !== DOCUMENT_UNAVAILABLE ? selectedId() : undefined}
        onLoadMore={() => void loadPage(page().next_cursor)}
        onRefresh={() => void loadPage(null, loadedPages)}
        onSelect={focusSelection}
      />
      <form
        class="mt-8 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm sm:p-8"
        aria-labelledby="upload-heading"
        onSubmit={submit}
      >
        <h2 id="upload-heading" tabindex={-1} class="text-xl font-semibold">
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
          aria-describedby={uploads.limits() ? 'pdf-upload-limits' : undefined}
          onChange={(event) => uploads.selectFile(event.currentTarget.files?.[0])}
          required
        />
        <Show when={uploads.limits()}>
          {(limits) => (
            <p id="pdf-upload-limits" class="mt-2 text-sm text-slate-600">
              Maximum {formatUploadSize(limits().max_upload_bytes)} and {limits().max_pages.toLocaleString()} pages per PDF.
            </p>
          )}
        </Show>
        <button
          class="mt-5 rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-700 disabled:opacity-50"
          type="submit"
          disabled={uploads.busy() || uploads.limits() === undefined}
        >
          {transferring() ? 'Uploading…' : 'Upload PDF'}
        </button>
      </form>

      <div aria-live="polite" tabindex={-1} ref={statusView}>
        <Show when={document()}>
          {(current) => (
            <section
              class="mt-5 rounded-2xl border border-slate-200 bg-white p-6 sm:p-8"
              aria-label="Processing status"
            >
              <p class="text-sm font-semibold text-slate-600">
                {readinessLabel(current())}
              </p>
              <Show when={statusError()}>
                <p class="mt-1 text-sm text-slate-700">Last known readiness is stale.</p>
              </Show>
              <h2 class="mt-1 break-words text-lg font-semibold">
                {current().filename || 'Uploaded PDF'}
              </h2>
              <DocumentOutcome
                document={current()}
                replaying={replaying()}
                replayError={replayError()}
                onRecover={recover}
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
          <Show when={statusError() !== DOCUMENT_UNAVAILABLE && selectedId()}>
            {(id) => (
              <button
                type="button"
                class="mt-2 text-sm font-semibold text-sky-800 underline"
                onClick={() => startMonitoring(id())}
              >
                Retry document readiness
              </button>
            )}
          </Show>
        </Show>
        <Show when={selectedId() && !document() && !statusError() && !deletionFeedback()}>
          <p class="mt-4 text-sm text-slate-700">Checking processing status…</p>
        </Show>
        <Show when={deletionFeedback() === 'pending' || deletionFeedback() === 'status-error'}>
          <p class="mt-4 text-sm font-semibold text-slate-900">Document deleted.</p>
          <p class="mt-4 text-sm text-slate-700">Original PDF cleanup is pending.</p>
        </Show>
        <Show when={deletionFeedback() === 'status-error'}>
          <p class="mt-2 text-sm text-red-700">Could not check original PDF cleanup.</p>
          <button
            type="button"
            class="mt-2 text-sm font-semibold text-sky-800 underline"
            onClick={() => {
              if (currentSelection) showAcceptedDeletion(currentSelection, 'pending');
            }}
          >
            Retry cleanup status
          </button>
        </Show>
        <Show when={deletionFeedback() === 'completed'}>
          <p class="mt-4 text-sm text-slate-700">Document deleted and original PDF removed.</p>
        </Show>
      </div>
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
  onRecover: (recovery: Recovery) => void;
  onCheckStatus: (id: string) => void;
}) {
  const failure = () => {
    const current = props.document;
    return current.status === 'failed' ? current : undefined;
  };
  const indexFailure = (): IndexRetryRequest | undefined => {
    const document = props.document;
    if (document.status === 'completed' && document.index?.status === 'failed') {
      return { document_id: document.document_id, failure_token: document.index.failure_token };
    }
  };
  const indexDescription = () => {
    const document = props.document;
    return document.status === 'completed' ? getIndexFeedback(document.index).description : undefined;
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
        <div class="mt-4 flex flex-wrap gap-x-4 gap-y-2 text-sm font-semibold text-sky-800">
          <a class="underline" href={paths.documents(props.document.document_id).pages(1)}>
            Open PDF preview
          </a>
          <a class="underline" href={getExtractionUrl(props.document.document_id)} rel="external">
            Open extraction JSON
          </a>
        </div>
        <Show when={indexDescription()}>
          {(message) => <p class="mt-2 text-sm text-slate-700">{message()}</p>}
        </Show>
      </Show>
      <Show when={props.document.status === 'completed' && !props.document.index}>
        <a class="mt-2 block text-sm font-semibold text-sky-800 underline" href="#upload-heading">
          Upload a replacement PDF
        </a>
        <details class="mt-2 text-sm text-slate-700">
          <summary class="cursor-pointer">Operator recovery</summary>
          <p class="mt-2">Confirm the missing job from the backend directory with the index status command.</p>
          <code class="mt-1 block break-all">
            uv run --locked --env-file ../.env python -m document_index status {props.document.document_id}
          </code>
          <p class="mt-2">Confirm the workers are running before uploading the replacement.</p>
        </details>
      </Show>
      <Show when={props.document.status === 'completed' && props.document.index?.status === 'ready'}>
        <a class="mt-2 block text-sm font-semibold text-sky-800 underline" href={paths.ask()}>
          Open Ask
        </a>
      </Show>
      <Show when={indexFailure()}>
        {(failed) => (
          <>
            <button
              class="mt-3 rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
              type="button"
              disabled={props.replaying}
              onClick={() => props.onRecover({ kind: 'indexing', failure: failed() })}
            >
              {props.replaying ? 'Submitting retry…' : 'Retry indexing'}
            </button>
            <Show when={props.replayError}>
              <p role="alert" class="mt-2 text-sm text-red-700">
                Could not retry indexing. Try again.
              </p>
            </Show>
          </>
        )}
      </Show>
      <Show when={failure()}>
        {(failed) => (
          <div class="mt-3 text-sm text-slate-700">
            <p>{failed().attempts} {failed().attempts === 1 ? 'attempt' : 'attempts'}</p>
            <Show when={failed().error_code === 'invalid' || failed().error_code === 'password_required'}>
              <p class="mt-2">Replaying this PDF will likely fail again.</p>
            </Show>
            <a class="mt-2 block font-semibold text-sky-800 underline" href="#upload-heading">
              Upload a replacement PDF
            </a>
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
                onClick={() => props.onRecover({ kind: 'extraction', failure: failed() })}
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
