import type { JSX } from '@solidjs/web';
import {
  createContext,
  createSignal,
  onSettled,
  useContext,
} from 'solid-js';

import {
  DocumentApiError,
  getStatus,
  getUploadLimits,
  getUploadStatus,
  isUploadId,
  uploadPdf,
} from './api';
import type { DocumentStatus, DocumentSummary, UploadId, UploadLimits, UploadProgress } from './api';
import { isPreparing } from './search-readiness';

const STORAGE_KEY = 'local-forge.pending-upload';
const POLL_INTERVAL_MS = 1500;
const BYTES_PER_MIB = 1024 * 1024;

type SavedUpload = {
  uploadId: UploadId;
  filename: string;
  byteSize: number;
};

type TransferProgress = { loaded: number; total: number | null };

type UploadPhase =
  | { kind: 'idle' }
  | { kind: 'sending'; attempt: SavedUpload; progress: TransferProgress }
  | { kind: 'confirming'; attempt: SavedUpload }
  | { kind: 'accepted'; documentId: DocumentSummary['document_id']; filename: string | null }
  | { kind: 'unconfirmed' | 'conflicted'; attempt: SavedUpload; message: string }
  | { kind: 'checking'; attempt: SavedUpload }
  | { kind: 'rejected'; filename: string; message: string };

type UploadContextValue = {
  phase: () => UploadPhase;
  selection: () => File | undefined;
  limits: () => UploadLimits | undefined;
  limitsError: () => boolean;
  acceptedReadiness: () => DocumentStatus | undefined;
  readinessError: () => boolean;
  readinessUnavailable: () => boolean;
  busy: () => boolean;
  selectFile: (file: File | undefined) => void;
  start: (file?: File) => boolean;
  checkStatus: () => void;
  checkReadiness: () => void;
  ensureLimits: () => void;
  retryLimits: () => void;
  dismiss: () => void;
};

const UploadContext = createContext<UploadContextValue>();

export function formatUploadSize(bytes: number): string {
  return bytes % BYTES_PER_MIB === 0
    ? `${(bytes / BYTES_PER_MIB).toLocaleString()} MiB`
    : `${bytes.toLocaleString()} bytes`;
}

export function useUploads(): UploadContextValue {
  return useContext(UploadContext);
}

function newUploadId(): UploadId {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const hex = Array.from(bytes, (byte, index) => {
    if (index === 6) byte = (byte & 0x0f) | 0x40;
    if (index === 8) byte = (byte & 0x3f) | 0x80;
    return byte.toString(16).padStart(2, '0');
  }).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function readSavedUpload(): SavedUpload | undefined {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (raw === null) return undefined;
    const value: unknown = JSON.parse(raw);
    if (
      typeof value === 'object' &&
      value !== null &&
      'uploadId' in value &&
      typeof value.uploadId === 'string' &&
      isUploadId(value.uploadId) &&
      'filename' in value &&
      typeof value.filename === 'string' &&
      value.filename.length > 0 &&
      'byteSize' in value &&
      typeof value.byteSize === 'number' &&
      Number.isSafeInteger(value.byteSize) &&
      value.byteSize >= 0
    ) {
      return {
        uploadId: value.uploadId,
        filename: value.filename,
        byteSize: value.byteSize,
      };
    }
  } catch {
    // Ignore malformed or unavailable storage and start clean.
  }
  try {
    window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Storage may be unavailable in private or restricted contexts.
  }
  return undefined;
}

function persistSavedUpload(upload: SavedUpload | undefined) {
  try {
    if (upload === undefined) window.sessionStorage.removeItem(STORAGE_KEY);
    else window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(upload));
  } catch {
    // The in-memory attempt still allows recovery for this page.
  }
}

function rejectionMessage(error: DocumentApiError): string {
  switch (error.status) {
    case 413:
      return 'The PDF exceeds the server’s upload size limit.';
    case 409:
      return 'This upload ID was already used for a different file.';
    case 410:
      return 'This upload attempt was deleted. Choose the PDF to upload it again.';
    default:
      return error.message;
  }
}

export function UploadProvider(props: { children: JSX.Element }) {
  const [phase, setPhase] = createSignal<UploadPhase>({ kind: 'idle' });
  const [selection, setSelection] = createSignal<File>();
  const [limits, setLimits] = createSignal<UploadLimits>();
  const [limitsError, setLimitsError] = createSignal(false);
  const [acceptedReadiness, setAcceptedReadiness] = createSignal<DocumentStatus>();
  const [readinessError, setReadinessError] = createSignal(false);
  const [readinessUnavailable, setReadinessUnavailable] = createSignal(false);

  let uploadController: AbortController | undefined;
  let statusController: AbortController | undefined;
  let limitsController: AbortController | undefined;
  let monitorController: AbortController | undefined;
  let monitorTimer: ReturnType<typeof setTimeout> | undefined;
  let monitorDocumentId: string | undefined;
  let savedUpload: SavedUpload | undefined;

  const busy = () => {
    const kind = phase().kind;
    return kind === 'sending' || kind === 'confirming' || kind === 'checking';
  };

  function loadLimits() {
    limitsController?.abort();
    const controller = new AbortController();
    limitsController = controller;
    setLimitsError(false);
    void getUploadLimits(controller.signal).then(
      (value) => {
        if (controller.signal.aborted) return;
        limitsController = undefined;
        setLimits(value);
      },
      () => {
        if (controller.signal.aborted) return;
        limitsController = undefined;
        setLimitsError(true);
      },
    );
  }

  function ensureLimits() {
    if (!limitsController && limits() === undefined) loadLimits();
  }

  function stopMonitoring() {
    monitorController?.abort();
    monitorController = undefined;
    clearTimeout(monitorTimer);
    monitorTimer = undefined;
    monitorDocumentId = undefined;
  }

  async function pollReadiness(documentId: string) {
    if (monitorDocumentId !== documentId) return;
    const controller = new AbortController();
    monitorController = controller;
    try {
      const next = await getStatus(documentId, controller.signal);
      if (controller.signal.aborted || monitorDocumentId !== documentId) return;
      setAcceptedReadiness(next);
      setReadinessError(false);
      setReadinessUnavailable(false);
      if (!isPreparing(next)) {
        stopMonitoring();
        return;
      }
    } catch (error) {
      if (controller.signal.aborted || monitorDocumentId !== documentId) return;
      if (error instanceof DocumentApiError && error.status === 404) {
        setReadinessUnavailable(true);
        stopMonitoring();
        return;
      }
      setReadinessError(true);
    }
    monitorTimer = setTimeout(
      () => void pollReadiness(documentId),
      POLL_INTERVAL_MS,
    );
  }

  function startMonitoring(documentId: string) {
    stopMonitoring();
    monitorDocumentId = documentId;
    void pollReadiness(documentId);
  }

  function clearSavedUpload() {
    savedUpload = undefined;
    persistSavedUpload(undefined);
  }

  function acceptUpload(
    documentId: DocumentSummary['document_id'],
    filename: string | null,
  ) {
    clearSavedUpload();
    setAcceptedReadiness(undefined);
    setReadinessError(false);
    setReadinessUnavailable(false);
    setPhase({ kind: 'accepted', documentId, filename });
    startMonitoring(documentId);
  }

  function rejectUpload(
    filename: string,
    error: DocumentApiError,
  ) {
    clearSavedUpload();
    setPhase({
      kind: 'rejected',
      filename,
      message: rejectionMessage(error),
    });
  }

  function unconfirmUpload(
    attempt: SavedUpload,
    message = 'The upload outcome is unknown. Check its status or retry the same file.',
  ) {
    setPhase({
      kind: 'unconfirmed',
      attempt,
      message,
    });
  }

  function updateProgress(uploadId: UploadId, progress: UploadProgress) {
    setPhase((current) => {
      if (current.kind !== 'sending' || current.attempt.uploadId !== uploadId) {
        return current;
      }
      return {
        ...current,
        progress: {
          loaded: progress.loaded,
          total: progress.total ?? current.progress.total,
        },
      };
    });
  }

  function markConfirming(uploadId: UploadId) {
    setPhase((current) => {
      if (current.kind !== 'sending' || current.attempt.uploadId !== uploadId) {
        return current;
      }
      return {
        kind: 'confirming',
        attempt: current.attempt,
      };
    });
  }

  function selectFile(file: File | undefined) {
    if (busy()) return;
    setSelection(file);
    const current = phase();
    if (current.kind === 'rejected') {
      setPhase({ kind: 'idle' });
    }
  }

  function start(selected?: File): boolean {
    const file = selected ?? selection();
    const configured = limits();
    if (!file || !configured || uploadController || statusController) return false;
    const saved = savedUpload;
    if (saved && (saved.filename !== file.name || saved.byteSize !== file.size)) {
      unconfirmUpload(saved, 'Choose the same PDF to retry this upload.');
      return false;
    }
    const uploadId = saved?.uploadId ?? newUploadId();

    if (!saved && file.size > configured.max_upload_bytes) {
      setPhase({
        kind: 'rejected',
        filename: file.name,
        message: `Choose a PDF of ${formatUploadSize(configured.max_upload_bytes)} or less.`,
      });
      return false;
    }

    const attempt = { uploadId, filename: file.name, byteSize: file.size };
    stopMonitoring();
    savedUpload = attempt;
    persistSavedUpload(attempt);
    setSelection(undefined);
    setPhase({
      kind: 'sending',
      attempt,
      progress: { loaded: 0, total: null },
    });

    const controller = new AbortController();
    uploadController = controller;
    void uploadPdf(
      file,
      uploadId,
      controller.signal,
      (progress) => updateProgress(uploadId, progress),
      () => markConfirming(uploadId),
    ).then(
      (summary) => {
        if (controller.signal.aborted) return;
        uploadController = undefined;
        acceptUpload(summary.document_id, summary.filename);
      },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        uploadController = undefined;
        if (error instanceof DocumentApiError && error.status === 409) {
          setPhase({ kind: 'conflicted', attempt, message: rejectionMessage(error) });
        } else if (error instanceof DocumentApiError) {
          rejectUpload(file.name, error);
        } else {
          unconfirmUpload(attempt);
        }
      },
    );
    return true;
  }

  function checkStatus() {
    const current = phase();
    if ((current.kind !== 'unconfirmed' && current.kind !== 'conflicted') || statusController) return;
    const controller = new AbortController();
    statusController = controller;
    const { attempt } = current;
    setPhase({ kind: 'checking', attempt });
    void getUploadStatus(attempt.uploadId, controller.signal).then(
      (result) => {
        if (controller.signal.aborted) return;
        statusController = undefined;
        if (result.status === 'accepted') {
          acceptUpload(result.document_id, attempt.filename);
        } else if (result.status === 'pending') {
          unconfirmUpload(attempt, 'Still waiting for confirmation.');
        } else {
          unconfirmUpload(attempt, 'The server has no record of this upload yet. Check again or retry the same PDF.');
        }
      },
      () => {
        if (controller.signal.aborted) return;
        statusController = undefined;
        unconfirmUpload(attempt, 'Could not check upload status. Try again.');
      },
    );
  }

  function checkReadiness() {
    const current = phase();
    if (current.kind !== 'accepted') return;
    setReadinessError(false);
    setReadinessUnavailable(false);
    startMonitoring(current.documentId);
  }

  function dismiss() {
    if (busy()) return;
    clearSavedUpload();
    setSelection(undefined);
    stopMonitoring();
    setAcceptedReadiness(undefined);
    setReadinessError(false);
    setReadinessUnavailable(false);
    setPhase({ kind: 'idle' });
  }

  onSettled(() => {
    savedUpload = readSavedUpload();
    if (savedUpload !== undefined) {
      unconfirmUpload(savedUpload);
      ensureLimits();
    }

    const warnBeforeLeaving = (event: BeforeUnloadEvent) => {
      if (!uploadController) return;
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', warnBeforeLeaving);
    return () => {
      window.removeEventListener('beforeunload', warnBeforeLeaving);
      uploadController?.abort();
      statusController?.abort();
      limitsController?.abort();
      stopMonitoring();
    };
  });

  return (
    <UploadContext
      value={{
        phase,
        selection,
        limits,
        limitsError,
        acceptedReadiness,
        readinessError,
        readinessUnavailable,
        busy,
        selectFile,
        start,
        checkStatus,
        checkReadiness,
        ensureLimits,
        retryLimits: loadLimits,
        dismiss,
      }}
    >
      {props.children}
    </UploadContext>
  );
}
