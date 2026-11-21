const documentsPath = '/api/documents';
const documentIdPattern = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

export type DocumentStatus = {
  document_id: string;
  filename: string | null;
  attempts: number;
} & (
  | { status: 'pending' | 'processing' }
  | { status: 'completed'; page_count: number }
  | { status: 'failed'; error_code: string }
);

export class DocumentApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export function isDocumentId(value: string): boolean {
  return documentIdPattern.test(value);
}

export function getExtractionUrl(id: string): string {
  return `${documentsPath}/${encodeURIComponent(id)}/extraction`;
}

function parseStatus(value: unknown): DocumentStatus {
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
      return { ...summary, status, page_count: value.page_count };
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

async function requestStatus(
  path: string,
  init: RequestInit,
  signal: AbortSignal,
) {
  const response = await fetch(path, {
    ...init,
    signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
  });
  const value: unknown = await response.json().catch(() => undefined);
  if (!response.ok) {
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
  return parseStatus(value);
}

export function uploadPdf(
  file: File,
  signal: AbortSignal,
): Promise<DocumentStatus> {
  const body = new FormData();
  body.append('file', file);
  return requestStatus(documentsPath, { method: 'POST', body }, signal);
}

export function getStatus(
  id: string,
  signal: AbortSignal,
): Promise<DocumentStatus> {
  return requestStatus(
    `${documentsPath}/${encodeURIComponent(id)}`,
    {},
    signal,
  );
}
