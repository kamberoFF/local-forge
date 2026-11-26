export const documentsPath = '/api/documents';
const documentIdPattern = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

type DocumentId = string & { readonly __brand: 'DocumentId' };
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

export function isDocumentId(value: string): value is DocumentId {
  return documentIdPattern.test(value);
}

function isIndexFailureToken(value: string): value is IndexFailureToken {
  return documentIdPattern.test(value);
}

export type DocumentPageReference = {
  documentId: string;
  pageNumber: number;
};

export type PageRange = { start: number; end: number };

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

export function getPagePreviewUrl(page: DocumentPageReference): string {
  return `${documentsPath}/${encodeURIComponent(page.documentId)}/pages/${page.pageNumber}/preview`;
}

export async function getRangedPagePreview(
  page: DocumentPageReference,
  range: PageRange,
  signal: AbortSignal,
) {
  const url = `${getPagePreviewUrl(page)}?start=${range.start}&end=${range.end}`;
  const response = await fetch(url, { cache: 'no-store', signal });
  if (!response.ok || response.headers.get('Content-Type') !== 'image/png') {
    throw new Error('Page preview unavailable.');
  }
  const status = response.headers.get('X-PDF-Highlight');
  return { png: await response.blob(), highlightUnavailable: status === 'unavailable' };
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

async function request(path: string, init: RequestInit, signal: AbortSignal): Promise<unknown> {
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
  signal: AbortSignal,
) {
  const body = new FormData();
  body.append('file', file);
  return parseAcceptance(await request(documentsPath, { method: 'POST', body }, signal));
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
