export const documentsPath = '/api/documents';
const uuidPattern = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
const UPLOAD_TIMEOUT_MS = 180_000;

export type UploadLimits = {
  max_upload_bytes: number;
  max_pages: number;
};

export type UploadProgress = {
  loaded: number;
  total: number | null;
};

type DocumentId = string & { readonly __brand: 'DocumentId' };
export type UploadId = ReturnType<Crypto['randomUUID']>;
type IndexFailureToken = string & { readonly __brand: 'IndexFailureToken' };

export type IndexRetryRequest = { document_id: DocumentId; failure_token: IndexFailureToken };

export type DocumentIndex =
  | { status: 'pending' | 'processing' | 'ready' | 'no_text'; attempts: number }
  | { status: 'failed'; attempts: number; failure_token: IndexFailureToken };

export type LibraryReadiness = 'empty' | 'preparing' | 'needs_attention' | 'ready';

export type DocumentSummary = {
  document_id: DocumentId;
  filename: string | null;
  attempts: number;
} & (
  | { status: 'pending' | 'processing' }
  | { status: 'completed'; page_count: number; index: DocumentIndex | null }
  | { status: 'failed'; error_code: string }
);

export type DocumentStatus =
  | Exclude<DocumentSummary, { status: 'failed' }>
  | (Extract<DocumentSummary, { status: 'failed' }> & {
      failure_token: string;
      failure_notification_confirmed: boolean;
    });

export type DocumentPage = {
  items: DocumentSummary[];
  next_cursor: string | null;
};

export class DocumentApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export class UploadUncertainError extends Error {
  constructor(message = 'The upload outcome is unknown.') {
    super(message);
  }
}

export function isDocumentId(value: string): value is DocumentId {
  return uuidPattern.test(value);
}

export function isUploadId(value: string): value is UploadId {
  return uuidPattern.test(value);
}

function isIndexFailureToken(value: string): value is IndexFailureToken {
  return uuidPattern.test(value);
}

export type DocumentPageReference = {
  documentId: string;
  pageNumber: number;
};

export type PageRange = { start: number; end: number };

export function parsePageRange(start: number, end: number): PageRange | undefined {
  if (Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 && start < end) {
    return { start, end };
  }
}

export function parseDocumentPage(
  documentId: unknown,
  pageNumber: unknown,
): DocumentPageReference | undefined {
  if (
    typeof documentId === 'string' &&
    isDocumentId(documentId) &&
    typeof pageNumber === 'number' &&
    Number.isSafeInteger(pageNumber) &&
    pageNumber > 0
  ) {
    return { documentId, pageNumber };
  }
}

export function getExtractionUrl(id: string): string {
  return `${documentsPath}/${encodeURIComponent(id)}/extraction`;
}

export async function getDocumentExtraction(id: string, signal: AbortSignal) {
  const value = await request(getExtractionUrl(id), { cache: 'no-store' }, signal);
  if (
    typeof value !== 'object' || value === null ||
    !('filename' in value) || (value.filename !== null && typeof value.filename !== 'string') ||
    !('pages' in value) || !Array.isArray(value.pages) || value.pages.length === 0
  ) throw new Error('The server returned an invalid extraction.');

  const pages = Array.from(value.pages, (page: unknown, index) => {
    if (
      typeof page !== 'object' || page === null ||
      !('page_number' in page) || page.page_number !== index + 1 ||
      !('text' in page) || typeof page.text !== 'string'
    ) throw new Error('The server returned invalid page text.');
    return { pageNumber: page.page_number, text: page.text };
  });
  return { filename: value.filename, pages };
}

function getPagePreviewUrl(page: DocumentPageReference): string {
  return `${documentsPath}/${encodeURIComponent(page.documentId)}/pages/${page.pageNumber}/preview`;
}

export async function getPagePreview(
  page: DocumentPageReference,
  range: PageRange | undefined,
  signal: AbortSignal,
) {
  const url = getPagePreviewUrl(page) + (range ? `?start=${range.start}&end=${range.end}` : '');
  const response = await fetch(url, { cache: 'no-store', signal });
  if (!response.ok || response.headers.get('Content-Type') !== 'image/png') {
    throw new DocumentApiError('Page preview unavailable.', response.status);
  }
  const status = response.headers.get('X-PDF-Highlight');
  return { png: await response.blob(), highlightUnavailable: range !== undefined && status !== 'applied' };
}

export async function getPageText(page: DocumentPageReference, signal: AbortSignal): Promise<string> {
  const path = `${documentsPath}/${encodeURIComponent(page.documentId)}/pages/${page.pageNumber}/text`;
  const value = await request(path, { cache: 'no-store' }, signal);
  if (
    typeof value === 'object' && value !== null &&
    'page_number' in value && value.page_number === page.pageNumber &&
    'text' in value && typeof value.text === 'string'
  ) return value.text;
  throw new Error('The server returned invalid page text.');
}

function parseIndex(value: unknown): DocumentIndex | null {
  if (value === null || value === undefined) return null;
  if (
    typeof value === 'object' && 'status' in value && 'attempts' in value &&
    typeof value.attempts === 'number' && Number.isSafeInteger(value.attempts) && value.attempts >= 0
  ) {
    const { status, attempts } = value;
    if (status === 'pending' || status === 'processing' || status === 'ready' || status === 'no_text') {
      return { status, attempts };
    }
    if (
      status === 'failed' && 'failure_token' in value &&
      typeof value.failure_token === 'string' && isIndexFailureToken(value.failure_token)
    ) return { status, attempts, failure_token: value.failure_token };
  }
  throw new Error('The server returned an invalid indexing status.');
}

function parseSummary(value: unknown): DocumentSummary {
  if (
    typeof value === 'object' &&
    value !== null &&
    'document_id' in value &&
    typeof value.document_id === 'string' &&
    isDocumentId(value.document_id) &&
    'filename' in value &&
    (typeof value.filename === 'string' || value.filename === null) &&
    'attempts' in value &&
    typeof value.attempts === 'number' &&
    Number.isInteger(value.attempts) &&
    value.attempts >= 0 &&
    'status' in value
  ) {
    const { document_id, filename, attempts, status } = value;
    const summary = { document_id, filename, attempts };
    if (status === 'pending' || status === 'processing')
      return { ...summary, status };
    if (
      status === 'completed' &&
      'page_count' in value &&
      typeof value.page_count === 'number' &&
      Number.isInteger(value.page_count) &&
      value.page_count > 0
    ) {
      return {
        ...summary, status, page_count: value.page_count,
        index: parseIndex('index' in value ? value.index : null),
      };
    }
    if (
      status === 'failed' &&
      'error_code' in value &&
      typeof value.error_code === 'string'
    ) {
      return { ...summary, status, error_code: value.error_code };
    }
  }
  throw new Error('The server returned an invalid document status.');
}

function parseAcceptance(value: unknown) {
  const summary = parseSummary(value);
  if (summary.status !== 'pending')
    throw new Error('The server returned an invalid processing confirmation.');
  return summary;
}

async function requestResponse(
  path: string,
  init: RequestInit,
  signal: AbortSignal,
): Promise<Response> {
  const response = await fetch(path, {
    ...init,
    signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
  });
  if (!response.ok) {
    const value: unknown = await response.json().catch(() => undefined);
    const detail =
      typeof value === 'object' && value !== null && 'detail' in value
        ? value.detail
        : undefined;
    throw new DocumentApiError(
      typeof detail === 'string'
        ? detail
        : 'Document services are unavailable.',
      response.status,
    );
  }
  return response;
}

async function request(
  path: string, init: RequestInit, signal: AbortSignal,
): Promise<unknown> {
  const response = await requestResponse(path, init, signal);
  return response.json().catch(() => undefined);
}

export type DeletionStatus = 'pending' | 'completed';

function deletionPath(id: string): string {
  return `${documentsPath}/${encodeURIComponent(id.toLowerCase())}/deletion`;
}

export async function deleteDocument(id: string, signal: AbortSignal): Promise<DeletionStatus> {
  const response = await requestResponse(
    `${documentsPath}/${encodeURIComponent(id)}`, { method: 'DELETE' }, signal,
  );
  if (response.status === 204) return 'completed';
  if (response.status === 202 && response.headers.get('Location') === deletionPath(id)) {
    return 'pending';
  }
  throw new Error('The server returned an invalid document deletion response.');
}

export async function getDeletionStatus(id: string, signal: AbortSignal): Promise<DeletionStatus> {
  const response = await requestResponse(deletionPath(id), { cache: 'no-store' }, signal);
  if (response.status === 204) return 'completed';
  if (response.status === 200) {
    const value: unknown = await response.json();
    if (
      typeof value === 'object' && value !== null &&
      'status' in value && value.status === 'pending' && Object.keys(value).length === 1
    ) return 'pending';
  }
  throw new Error('The server returned an invalid document cleanup status.');
}

export async function listDocuments(
  cursor: string | null,
  signal: AbortSignal,
): Promise<DocumentPage> {
  const query = cursor === null ? '' : `?cursor=${encodeURIComponent(cursor)}`;
  const value = await request(`${documentsPath}${query}`, {}, signal);
  if (
    typeof value === 'object' &&
    value !== null &&
    'items' in value &&
    Array.isArray(value.items) &&
    'next_cursor' in value &&
    (value.next_cursor === null ||
      (typeof value.next_cursor === 'string' && value.next_cursor.length > 0))
  ) {
    return { items: value.items.map(parseSummary), next_cursor: value.next_cursor };
  }
  throw new Error('The server returned an invalid document page.');
}

export async function getLibraryReadiness(signal: AbortSignal): Promise<LibraryReadiness> {
  const value = await request(`${documentsPath}/readiness`, { cache: 'no-store' }, signal);
  if (typeof value === 'object' && value !== null && 'status' in value) {
    const { status } = value;
    if (status === 'empty' || status === 'preparing' || status === 'needs_attention' || status === 'ready') {
      return status;
    }
  }
  throw new Error('The server returned invalid library readiness.');
}

export async function retryIndex(retry: IndexRetryRequest, signal: AbortSignal) {
  const summary = parseSummary(await request(
    `${documentsPath}/${encodeURIComponent(retry.document_id)}/retry-index`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ failure_token: retry.failure_token }),
    },
    signal,
  ));
  if (
    summary.document_id !== retry.document_id || summary.status !== 'completed' ||
    summary.index?.status !== 'pending'
  ) throw new Error('The server returned an invalid indexing retry confirmation.');
  return summary;
}

export async function uploadPdf(
  file: File,
  uploadId: UploadId,
  signal: AbortSignal,
  onProgress: (progress: UploadProgress) => void,
  onTransferComplete: () => void,
): Promise<DocumentSummary> {
  const body = new FormData();
  body.append('file', file);
  body.append('upload_id', uploadId);

  return new Promise<DocumentSummary>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let settled = false;
    const abort = () => xhr.abort();
    const settle = (finish: () => void) => {
      if (settled) return;
      settled = true;
      signal.removeEventListener('abort', abort);
      xhr.upload.onprogress = null;
      xhr.upload.onload = null;
      xhr.onload = null;
      xhr.onerror = null;
      xhr.ontimeout = null;
      xhr.onabort = null;
      finish();
    };

    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    signal.addEventListener('abort', abort, { once: true });

    xhr.open('POST', documentsPath);
    xhr.responseType = 'json';
    xhr.timeout = UPLOAD_TIMEOUT_MS;
    xhr.upload.onprogress = (event) => {
      onProgress({
        loaded: event.loaded,
        total: event.lengthComputable ? event.total : null,
      });
    };
    xhr.upload.onload = () => onTransferComplete();
    xhr.onload = () => {
      const value = parseResponseBody(xhr.response);
      if (xhr.status === 202) {
        try {
          const accepted = parseSummary(value);
          settle(() => resolve(accepted));
        } catch (error) {
          settle(() => reject(
            new UploadUncertainError(
              error instanceof Error ? error.message : undefined,
            ),
          ));
        }
        return;
      }
      if (xhr.status >= 400 && xhr.status < 500) {
        settle(() => reject(new DocumentApiError(
          responseDetail(value) ?? 'Document services are unavailable.',
          xhr.status,
        )));
        return;
      }
      settle(() => reject(new UploadUncertainError()));
    };
    xhr.onerror = () => settle(() => reject(new UploadUncertainError()));
    xhr.ontimeout = () => settle(() => reject(new UploadUncertainError()));
    xhr.onabort = () => settle(() => reject(new DOMException('Aborted', 'AbortError')));
    xhr.send(body);
  });
}

function parseResponseBody(value: unknown): unknown {
  if (typeof value !== 'string') return value;
  try {
    return JSON.parse(value);
  } catch {
    return undefined;
  }
}

function responseDetail(value: unknown): string | undefined {
  if (
    typeof value === 'object' && value !== null &&
    'detail' in value && typeof value.detail === 'string'
  ) return value.detail;
}

export type UploadStatus =
  | { status: 'pending' }
  | { status: 'accepted'; document_id: DocumentId }
  | { status: 'absent' };

export async function getUploadStatus(
  uploadId: UploadId,
  signal: AbortSignal,
): Promise<UploadStatus> {
  const value = await request(
    `${documentsPath}/uploads/${encodeURIComponent(uploadId)}`,
    { cache: 'no-store' },
    signal,
  );
  if (typeof value === 'object' && value !== null && 'status' in value) {
    if (value.status === 'pending' && Object.keys(value).length === 1) {
      return { status: 'pending' };
    }
    if (value.status === 'absent' && Object.keys(value).length === 1) {
      return { status: 'absent' };
    }
    if (
      value.status === 'accepted' &&
      'document_id' in value &&
      typeof value.document_id === 'string' &&
      isDocumentId(value.document_id) &&
      Object.keys(value).length === 2
    ) {
      return { status: 'accepted', document_id: value.document_id };
    }
  }
  throw new Error('The server returned an invalid upload status.');
}

export async function getUploadLimits(signal: AbortSignal): Promise<UploadLimits> {
  const value = await request(`${documentsPath}/upload-limits`, { cache: 'no-store' }, signal);
  if (
    typeof value === 'object' && value !== null &&
    'max_upload_bytes' in value && typeof value.max_upload_bytes === 'number' &&
    Number.isSafeInteger(value.max_upload_bytes) && value.max_upload_bytes > 0 &&
    'max_pages' in value && typeof value.max_pages === 'number' &&
    Number.isSafeInteger(value.max_pages) && value.max_pages > 0
  ) {
    return { max_upload_bytes: value.max_upload_bytes, max_pages: value.max_pages };
  }
  throw new Error('The server returned invalid upload limits.');
}

export async function getStatus(
  id: string,
  signal: AbortSignal,
): Promise<DocumentStatus> {
  const value = await request(`${documentsPath}/${encodeURIComponent(id)}`, {}, signal);
  const summary = parseSummary(value);
  if (summary.status !== 'failed') return summary;
  if (
    typeof value === 'object' &&
    value !== null &&
    'failure_token' in value &&
    typeof value.failure_token === 'string' &&
    isDocumentId(value.failure_token) &&
    'failure_notification_confirmed' in value &&
    typeof value.failure_notification_confirmed === 'boolean'
  ) {
    return {
      ...summary,
      failure_token: value.failure_token,
      failure_notification_confirmed: value.failure_notification_confirmed,
    };
  }
  throw new Error('The server returned invalid failure details.');
}

export async function replayDocument(
  failure: Extract<DocumentStatus, { status: 'failed' }>,
  signal: AbortSignal,
) {
  return parseAcceptance(await request(
    `${documentsPath}/${encodeURIComponent(failure.document_id)}/replay`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ failure_token: failure.failure_token }),
    },
    signal,
  ));
}
