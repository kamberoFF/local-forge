import { useLocation, useSearchParams } from '@solidjs/router';
import { createContext, createEffect, createMemo, createSignal, onSettled, useContext } from 'solid-js';
import type { ParentProps } from 'solid-js';

import { paths } from '../../router';
import { deleteDocument, DocumentApiError, getDeletionStatus, getStatus, isDocumentId, listDocuments, replayDocument, retryIndex } from './api';
import type { DeletionStatus, DocumentPage, DocumentStatus, DocumentSummary, IndexRetryRequest } from './api';
import { isPreparing } from './search-readiness';
import { useUploads } from './upload-context';

const POLL_INTERVAL_MS = 1500;
export const DOCUMENT_UNAVAILABLE = 'This document is unavailable.';
export const DOCUMENT_STATUS_ERROR = 'Could not check document readiness.';

export type Recovery =
  | { kind: 'extraction'; failure: Extract<DocumentStatus, { status: 'failed' }> }
  | { kind: 'indexing'; failure: IndexRetryRequest };
type Detail = {
  status?: DocumentStatus;
  filename?: string | null;
  checkedAt?: Date;
  statusError?: string;
  checking?: boolean;
  recovery?: 'submitting' | 'error';
};
type ReadRequest = { controller: AbortController; timer?: ReturnType<typeof setTimeout> };
type StatusMonitor = ReadRequest & { followUntilFinished: boolean };
type DeletionFeedback = DeletionStatus | 'submitting' | 'failed' | 'status-error';
type CollectionRequest = {
  controller: AbortController;
  updates: Map<string, DocumentSummary | null>;
  refreshing: boolean;
};

export type Replacement = 'unlocked' | 'replacement';

export function documentHref(id: string) {
  return `${paths()}?document=${encodeURIComponent(id)}`;
}

function createDocumentWorkspace() {
  const uploads = useUploads();
  const location = useLocation();
  const [search] = useSearchParams();
  const onDocuments = () => location.pathname === paths();
  const selectedId = createMemo(() => {
    const id = search.document;
    return onDocuments() && typeof id === 'string' && isDocumentId(id) ? id.toLowerCase() : undefined;
  });
  const [details, setDetails] = createSignal(new Map<string, Detail>());
  const [page, setPage] = createSignal<DocumentPage>({ items: [], next_cursor: null });
  const [loadingCollection, setLoadingCollection] = createSignal(true);
  const [collectionError, setCollectionError] = createSignal(false);
  const [collectionRefreshError, setCollectionRefreshError] = createSignal(false);
  const [deletionFeedback, setDeletionFeedback] = createSignal<DeletionFeedback>();
  const [activityRequest, openActivity] = createSignal<{ documentId?: string }>();
  const [uploadRequest, requestUpload] = createSignal<{ replacement?: Replacement }>();
  let currentSelection: string | undefined;
  const monitors = new Map<string, StatusMonitor>();
  const deletions = new Map<string, AbortController>();
  const acceptedDeletions = new Map<string, DeletionStatus>();
  const recoveries = new Map<string, AbortController>();
  let cleanupMonitor: ReadRequest | undefined;
  let collectionRequest: CollectionRequest | undefined;
  let loadedPages = 0;

  function noteDetail(id: string, detail: Partial<Detail>) {
    setDetails((previous) => new Map(previous).set(id, { ...previous.get(id), ...detail }));
  }

  async function loadPage(cursor: string | null, refreshPages = 0) {
    const refreshing = refreshPages > 0;
    if (collectionRequest) {
      if (refreshing || !collectionRequest.refreshing) return;
      collectionRequest.controller.abort();
    }
    const request: CollectionRequest = { controller: new AbortController(), updates: new Map(), refreshing };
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
          items: cursor === null ? items : [...previous.items, ...items.filter((item) => !previousIds.has(item.document_id))],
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

  function openLibrary() {
    if (!collectionRequest && !loadedPages) void loadPage(null);
  }

  function updateListedDocument(id: string, summary: DocumentSummary | null) {
    collectionRequest?.updates.set(id, summary);
    setPage((previous) => ({
      ...previous,
      items: previous.items.flatMap((item) => item.document_id === id ? summary ?? [] : item),
    }));
  }

  function stopMonitoring(id: string) {
    const monitor = monitors.get(id);
    if (!monitor) return;
    monitor.controller.abort();
    clearTimeout(monitor.timer);
    monitors.delete(id);
  }

  async function poll(id: string, monitor: StatusMonitor) {
    const { signal } = monitor.controller;
    try {
      const next = await getStatus(id, signal);
      if (signal.aborted) return;
      noteDetail(id, { status: next, checkedAt: new Date(), statusError: undefined, checking: false });
      updateListedDocument(id, next);
      if (!isPreparing(next)) {
        stopMonitoring(id);
        return;
      }
    } catch (error) {
      if (signal.aborted) return;
      const filename = page().items.find((item) => item.document_id === id)?.filename;
      if (error instanceof DocumentApiError && error.status === 404) {
        noteDetail(id, { filename, checkedAt: new Date(), statusError: DOCUMENT_UNAVAILABLE, checking: false });
        updateListedDocument(id, null);
        stopMonitoring(id);
        return;
      }
      noteDetail(id, { filename, statusError: DOCUMENT_STATUS_ERROR, checking: false });
    }
    monitor.timer = setTimeout(() => void poll(id, monitor), POLL_INTERVAL_MS);
  }

  function monitorStatus(id: string, followUntilFinished = false) {
    if (acceptedDeletions.has(id) || recoveries.has(id)) return;
    const monitor: StatusMonitor = {
      controller: new AbortController(),
      followUntilFinished: followUntilFinished || (monitors.get(id)?.followUntilFinished ?? false),
    };
    stopMonitoring(id);
    monitors.set(id, monitor);
    void poll(id, monitor);
  }

  function checkStatus(id: string, followUntilFinished = false) {
    if (acceptedDeletions.has(id) || recoveries.has(id)) return;
    noteDetail(id, { checking: true });
    monitorStatus(id, followUntilFinished);
  }

  function stopCleanupMonitoring() {
    cleanupMonitor?.controller.abort();
    clearTimeout(cleanupMonitor?.timer);
    cleanupMonitor = undefined;
  }

  async function pollCleanup(id: string, monitor: ReadRequest) {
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
    setDeletionFeedback(status);
    if (status === 'pending') {
      const monitor = { controller: new AbortController() };
      cleanupMonitor = monitor;
      void pollCleanup(id, monitor);
    }
  }

  async function submitDeletion(id: string) {
    if (id !== currentSelection || deletions.has(id)) return;
    const controller = new AbortController();
    const { signal } = controller;
    deletions.set(id, controller);
    setDeletionFeedback('submitting');
    try {
      const status = await deleteDocument(id, signal);
      if (signal.aborted) return;
      acceptedDeletions.set(id, status);
      const upload = uploads.phase();
      if (upload.kind === 'accepted' && upload.documentId === id) uploads.dismiss();
      stopMonitoring(id);
      recoveries.get(id)?.abort();
      setDetails((previous) => {
        const next = new Map(previous);
        next.delete(id);
        return next;
      });
      updateListedDocument(id, null);
      if (currentSelection === id) showAcceptedDeletion(id, status);
    } catch {
      if (!signal.aborted && currentSelection === id) setDeletionFeedback('failed');
    } finally {
      deletions.delete(id);
    }
  }

  async function recover(recovery: Recovery) {
    const id = recovery.failure.document_id;
    if (recoveries.has(id) || deletions.has(id) || acceptedDeletions.has(id)) return;
    const request = new AbortController();
    recoveries.set(id, request);
    stopMonitoring(id);
    noteDetail(id, { recovery: 'submitting' });
    try {
      const accepted = recovery.kind === 'extraction'
        ? await replayDocument(recovery.failure, request.signal)
        : await retryIndex(recovery.failure, request.signal);
      if (request.signal.aborted) return;
      noteDetail(id, { status: accepted, statusError: undefined, recovery: undefined });
      updateListedDocument(id, accepted);
      recoveries.delete(id);
      checkStatus(id, true);
    } catch (error) {
      if (request.signal.aborted) return;
      recoveries.delete(id);
      if (error instanceof DocumentApiError && (error.status === 409 || error.status === 404)) {
        noteDetail(id, { recovery: undefined });
        checkStatus(id, true);
      } else {
        noteDetail(id, { recovery: 'error' });
      }
    } finally {
      recoveries.delete(id);
    }
  }

  createEffect(selectedId, (id) => {
    if (id === currentSelection) return;
    if (currentSelection && !monitors.get(currentSelection)?.followUntilFinished) stopMonitoring(currentSelection);
    currentSelection = id;
    stopCleanupMonitoring();
    const deletionStatus = id ? acceptedDeletions.get(id) : undefined;
    if (id && deletionStatus) {
      showAcceptedDeletion(id, deletionStatus);
      return;
    }
    setDeletionFeedback(id && deletions.has(id) ? 'submitting' : undefined);
    if (id) monitorStatus(id);
  });

  const hasUnselectedPreparingRows = createMemo(
    () => page().items.some((item) => item.document_id !== selectedId() && isPreparing(item)),
  );
  createEffect(hasUnselectedPreparingRows, (hasPreparingRows) => {
    if (!hasPreparingRows) return;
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
  });

  createEffect(onDocuments, (visible, wasVisible) => {
    if (!visible) return;
    if (wasVisible === false && loadedPages) void loadPage(null, loadedPages);
    else openLibrary();
  });

  createEffect(() => {
    const phase = uploads.phase();
    return phase.kind === 'accepted' ? phase.documentId : undefined;
  }, (id) => {
    if (!id) return;
    monitorStatus(id, true);
    if (collectionRequest && !loadedPages) {
      collectionRequest.controller.abort();
      collectionRequest = undefined;
    }
    void loadPage(null, loadedPages);
  });

  onSettled(() => () => {
    collectionRequest?.controller.abort();
    stopCleanupMonitoring();
    for (const request of recoveries.values()) request.abort();
    for (const request of deletions.values()) request.abort();
    for (const id of monitors.keys()) stopMonitoring(id);
  });

  return {
    selectedId, details, page, loadingCollection, collectionError, collectionRefreshError,
    deletionFeedback, activityRequest, uploadRequest, checkStatus, recover, submitDeletion,
    retryCleanupStatus: (id: string) => showAcceptedDeletion(id, 'pending'),
    loadMore: () => void loadPage(page().next_cursor),
    refreshLibrary: () => void loadPage(null, loadedPages),
    openActivity: (documentId?: string) => {
      if (loadedPages && documentId === undefined) void loadPage(null, loadedPages);
      else openLibrary();
      if (documentId && documentId !== 'upload') checkStatus(documentId, true);
      openActivity({ documentId });
    },
    openUpload: (replacement?: Replacement) => {
      uploads.ensureLimits();
      requestUpload({ replacement });
    },
  };
}

const DocumentWorkspaceContext = createContext<ReturnType<typeof createDocumentWorkspace>>();

export function DocumentWorkspaceProvider(props: ParentProps) {
  const workspace = createDocumentWorkspace();
  return <DocumentWorkspaceContext value={workspace}>{props.children}</DocumentWorkspaceContext>;
}

export function useDocumentWorkspace() {
  return useContext(DocumentWorkspaceContext);
}
