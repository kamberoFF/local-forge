import type { DocumentIndex, DocumentSummary } from './api';

const indexFeedback = {
  pending: { label: 'Queued for indexing', description: 'Waiting for the index worker.' },
  processing: {
    label: 'Preparing for search',
    description: 'Building searchable passages from the extracted text.',
  },
  failed: {
    label: 'Indexing failed',
    description: 'Search preparation failed. Retry indexing to use the saved extraction.',
  },
  ready: { label: 'Ready to ask', description: undefined },
  no_text: {
    label: 'No searchable text',
    description: 'Upload a PDF with extractable text to ask questions about it.',
  },
} satisfies Record<DocumentIndex['status'], { label: string; description: string | undefined }>;

const failureMessages: ReadonlyMap<string, string> = new Map([
  ['empty', 'The PDF is empty.'],
  ['non_pdf', 'The uploaded file must be a PDF.'],
  ['invalid', 'The PDF is malformed or unreadable. Export a fresh copy and upload it again.'],
  ['password_required', 'The PDF requires a password.'],
  ['upload_too_large', 'The PDF exceeds the upload size limit.'],
  ['too_many_pages', 'The PDF exceeds the page limit. Split it and upload a smaller PDF.'],
  ['output_too_large', 'The extracted text exceeds the size limit. Upload a smaller PDF.'],
  ['processing_interrupted', 'Processing was interrupted repeatedly.'],
  ['processing_unavailable', 'An original or a processing service was unavailable.'],
]);

export function extractionErrorCode(document: DocumentSummary) {
  return document.status === 'failed' && failureMessages.has(document.error_code) ? document.error_code : undefined;
}

export function extractionDescription(document: DocumentSummary) {
  switch (document.status) {
    case 'pending': return document.attempts ? 'Waiting to retry.' : 'Waiting for a worker.';
    case 'processing': return 'Extracting text and page references.';
    case 'completed': return `${document.page_count} ${document.page_count === 1 ? 'page' : 'pages'} extracted`;
    case 'failed': return failureMessages.get(document.error_code) ?? 'Processing failed.';
  }
}

export function readinessTone(document: DocumentSummary) {
  if (document.status === 'completed' && document.index?.status === 'ready') return 'ready';
  return isPreparing(document) ? 'working' : 'issue';
}

export function completedDocument(document: DocumentSummary) {
  return document.status === 'completed' ? document : undefined;
}

export function processingDescription(document: DocumentSummary) {
  return document.status === 'completed'
    ? getIndexFeedback(document.index).description ?? 'This PDF is ready to use in an answer.'
    : extractionDescription(document);
}

export const readinessClasses = {
  ready: 'bg-success-soft text-success',
  working: 'bg-warning-soft text-warning',
  issue: 'bg-danger-soft text-danger',
};

export function processingStage(document: DocumentSummary) {
  return document.status === 'completed' ? 'Search preparation' : 'Text extraction';
}

export function processingAttempts(document: DocumentSummary) {
  return document.status === 'completed' ? document.index?.attempts : document.attempts;
}

export function getIndexFeedback(index: DocumentIndex | null) {
  if (!index) return {
    label: 'Index unavailable',
    description: 'The saved extraction has no usable index. Upload the PDF again to start search preparation.',
  };
  if (index.status === 'pending' && index.attempts) return {
    label: 'Queued for indexing · Waiting to retry',
    description: 'The index worker will retry automatically.',
  };
  return indexFeedback[index.status];
}

export function isPreparing(document: DocumentSummary) {
  return document.status === 'pending' || document.status === 'processing' ||
    (document.status === 'completed' &&
      (document.index?.status === 'pending' || document.index?.status === 'processing'));
}

export function readinessLabel(document: DocumentSummary): string {
  switch (document.status) {
    case 'pending':
      return document.attempts ? 'Queued for extraction · Waiting to retry' : 'Queued for extraction';
    case 'processing':
      return 'Extracting text';
    case 'failed':
      return 'Extraction failed';
    case 'completed':
      return getIndexFeedback(document.index).label;
  }
}
